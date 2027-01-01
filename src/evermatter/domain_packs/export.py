"""Export (design D11; tasks 4.1 to 4.3): build a pack from the selected parts, check every text, write one zip.

Export reads each selected collection's manifest, each selected skill page and each selected vocabulary entry, and nothing
else: no row, no other page. It writes only when no finding is refused and the caller accepts every listed finding.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from .. import (
    memory_refs,
    page_names,
    record_memory,
    relation_registry,
    reserved_paths,
    structured_collections,
    vault,
    vault_skills,
    writer_lease,
)
from .. import vocabulary as vocabularies
from ..cli_ops import OpError
from ..collection_store.connection import CollectionStoreError
from ..governance import egress
from ..query_engine import sql_views
from ..vault_store import read
from ..vocabulary import registry
from . import build, collisions, export_checks, source, symbols, yaml_text
from . import format as pack_format
from . import record as record_mod
from .errors import PackError, raise_if_busy
from .export_checks import LISTED, REFUSED, Finding, Text

WRITTEN, NEEDS_ACCEPTANCE, REFUSED_STATUS = "written", "needs_acceptance", "refused"
PUBLICATION_UNCERTAIN = "publication_uncertain"
#: The pack file's own name in a finding, where a part id would say which part holds the text.
PACK_PART = pack_format.PACK_FILE
# A part id from a title: format shaping (the slug form `symbols.SLUG` fixes), not a reading of the title's meaning.
_NOT_SLUG = re.compile(r"[^a-z0-9]+")


@dataclass(slots=True)
class _Part:
    """One selected part as read from the vault, before its symbols are written."""

    id: str
    kind: str
    title: str
    front: dict[str, Any] = field(default_factory=dict)
    body: str = ""
    #: The vault path of the manifest or skill page, and the identity the vault gave the collection or the skill.
    page: str | None = None
    identity: str | None = None
    registry: str | None = None
    entries: dict[str, Any] = field(default_factory=dict)
    #: A collection's item schema as the vault holds it, for the link relations its fields use.
    schema: Any = None
    #: The file the part is written to and its text, set once the part has its id and its symbols.
    file: str = ""
    text: str = ""

    @property
    def path(self) -> str | None:
        """The folder below the managed root that the part's page lives in."""
        return None if self.page is None else build.link_target(self.page).rpartition("/")[0]


@dataclass(frozen=True, slots=True)
class Chosen:
    """A checked selection: the reference and the chosen id of each collection and skill, and the keys of each registry."""

    collections: list[tuple[str, str]]
    skills: list[tuple[str, str]]
    vocabulary: Mapping[str, Sequence[str]]
    capabilities: tuple[pack_format.Capability, ...]


def export(
    root: Path, *, pack_id: str, version: str, title: str, description: str,
    collections: Sequence[str | Mapping[str, str]] = (), skills: Sequence[str | Mapping[str, str]] = (),
    vocabulary: Mapping[str, Sequence[str]] | None = None,
    capabilities: Sequence[Mapping[str, Any]] = (), accept: Sequence[str] = (), to: str | None = None, surface: str,
) -> dict[str, Any]:
    """Build the pack from the selection and write its zip, or say what must change first."""
    root = Path(root)
    if to is not None and surface != source.LOCAL:
        raise PackError("PACK_SOURCE_NOT_ALLOWED", "a remote call cannot write to a path on the host.",
                        "Leave out the path and take the zip from the vault with the existing file download.")
    pack_format.check_identity(pack_id, version)
    selected = chosen(collections, skills, vocabulary, capabilities)
    parts = [*_collections(root, selected.collections), *_skills(root, selected.skills), *_vocabulary(root, selected.vocabulary)]
    manifest, findings = drafted(root, parts, pack_id, version, title, description, selected.capabilities)
    refusals = [item for item in findings if item.effect == REFUSED]
    if refusals:
        return _result(REFUSED_STATUS, findings, parts, (
            f"Nothing was written: {len(refusals)} finding{'s' if len(refusals) != 1 else ''} cannot travel in a pack. "
            "Fix each one named in refused, then export again."))
    files = written_files(manifest, parts)
    data = source.zip_bytes(files)
    # The importer's own reader is the last check: the pack that would be written is one that preview can read.
    pack_format.read_zip(data)
    listed = [item for item in findings if item.effect == LISTED]
    accepted = set(accept)
    waiting = [item for item in listed if item.id not in accepted]
    if waiting:
        return _result(NEEDS_ACCEPTANCE, findings, parts, (
            f"Nothing was written yet: {len(waiting)} item{'s' if len(waiting) != 1 else ''} need the user's say. "
            "Show the user each item in listed, then export again with accept set to the ids the user accepts."))
    written = _write(root, pack_id, version, data, to)
    if "durability" in written:
        location = written["path"]
        outcome = (f"The new zip is readable at {location}. Its durability could not be verified."
                   if written["written"] else f"Publication at {location} could not be verified. Check the file before exporting again.")
        return _result(PUBLICATION_UNCERTAIN, findings, parts, outcome, files=files, written=written)
    return _result(WRITTEN, findings, parts, (
        f"Exported {title} {version} to {written['path']}. The name check misses the cases in not_covered, "
        "so check the pack before the user shares it."), files=files, written=written)


def drafted(
    root: Path, parts: list[_Part], pack_id: str, version: str, title: str, description: str,
    capabilities: tuple[pack_format.Capability, ...], *, part_of: Callable[[str], str | None] | None = None,
    name_check: Callable[[Path, list[Text]], export_checks.NameCheck] | None = None,
) -> tuple[dict[str, Any], list[Finding]]:
    """Write the text of each part. Return the manifest of the pack that the parts make, and what the checks find in it.

    Without ``part_of`` and ``name_check`` the links and the names are read from the vault as it is now. The audit of an
    earlier export gives its own (`save_audit_packs`).
    """
    _name_parts(parts)
    pack_format.check_capability_skills(capabilities, {part.id for part in parts if part.kind == pack_format.KIND_SKILL})
    refused = _symbolise(parts, part_of or _part_finder(root, parts))
    manifest = _manifest(pack_id, version, title, description, parts, capabilities)
    return manifest, [
        *refused, *_vocabulary_findings(root, parts), *_checks(root, parts, manifest, name_check or export_checks.name_check)]


def written_files(manifest: Mapping[str, Any], parts: Sequence[_Part]) -> dict[str, bytes]:
    """The bytes of each file of the pack, by its name in the zip."""
    return {pack_format.PACK_FILE: _dump(manifest).encode(), **{item.file: item.text.encode() for item in parts}}


# --- reading the selection -------------------------------------------------------------------------------------------


def chosen(collections: object, skills: object, vocabulary: object, capabilities: object) -> Chosen:
    """The selection of a call, or the refusal of one that is empty, malformed or beyond the limits of a pack."""
    collection_items = _selection_list(collections, "collections")
    skill_items = _selection_list(skills, "skills")
    selected_vocabulary = {} if vocabulary is None else vocabulary
    if not isinstance(selected_vocabulary, Mapping):
        raise PackError("PACK_EXPORT_SELECTION_INVALID", "Vocabulary must be a mapping.",
                        "Give each registry name a list of key strings.")
    count = len(collection_items) + len(skill_items) + len(selected_vocabulary)
    if not count:
        raise PackError("PACK_EXPORT_EMPTY", "nothing is selected.", "Select at least one collection, skill or vocabulary key to export.")
    pack_format.check_part_limit(count)
    collection_parts = _selections(collection_items, "collections")
    skill_parts = _selections(skill_items, "skills")
    _check_vocabulary_selection(selected_vocabulary)
    raw_capabilities = capabilities
    if capabilities is None or isinstance(capabilities, tuple):
        raw_capabilities = list(capabilities or ())
    return Chosen(collection_parts, skill_parts, selected_vocabulary, pack_format.parse_capabilities(raw_capabilities))

def _selection_list(value: object, field: str) -> Sequence[object]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise PackError("PACK_EXPORT_SELECTION_INVALID", f"The {field} selection must be a list.",
                        "List references as text or as mappings with ref and optional id.")
    return value


def _selections(items: Sequence[object], field: str) -> list[tuple[str, str]]:
    selections = []
    for position, item in enumerate(items, start=1):
        reference, part_id = (item.get("ref"), item.get("id", "")) if isinstance(item, Mapping) else (item, "")
        if not isinstance(reference, str) or not reference.strip() or not isinstance(part_id, str):
            raise PackError("PACK_EXPORT_SELECTION_INVALID", f"Entry {position} in {field} needs a reference and optional id as text.",
                            "Pass a reference or a mapping with ref and optional id.")
        if part_id and not symbols.SLUG.fullmatch(part_id):
            raise PackError("PACK_PART_INVALID", f"Entry {position} in {field} has an invalid part id.",
                            "Use lowercase words joined by hyphens.")
        selections.append((reference, part_id))
    return selections


def _check_vocabulary_selection(selected: Mapping[str, Sequence[str]]) -> None:
    for position, (name, keys) in enumerate(selected.items(), start=1):
        if not isinstance(name, str) or not isinstance(keys, (list, tuple)) or not all(isinstance(key, str) for key in keys):
            raise PackError("PACK_EXPORT_SELECTION_INVALID", f"Vocabulary selection {position} is malformed.",
                            "Give the registry name as text and its keys as a list of strings.")


def _collections(root: Path, selected: Sequence[tuple[str, str]]) -> list[_Part]:
    found = []
    if not selected:
        return found
    try:
        manifests = record_memory.collection_manifests_for_export(
            root, [ref for ref, _ in selected], proof=collisions.Inventory(root).proof, limit=pack_format.MAX_PART_BYTES,
        )
    except (OpError, CollectionStoreError) as refusal:
        raise_if_busy(refusal)  # A new collection still being set up is no selection fault: the caller retries shortly.
        # The store itself refused (publication held, ownership unavailable, a cutover that failed), so no selection is to blame.
        # The refusal's own text can name a collection, and terminal redaction could reopen it, so only its code goes in the details.
        raise PackError("PACK_EXPORT_STORE_REFUSED", "The collection store could not read the selected collections, so nothing was exported.",
                        "Your selection was not refused. Run pack.export again with the same selection once the collection store has finished; "
                        "if the same store code returns, run `evermatter doctor`, which reports what holds the collection store.", store_code=refusal.code) from refusal
    except structured_collections.CollectionError as error:
        # Echoing the selector lets terminal redaction reopen the refused manifest.
        subject = "The manifest for collection 1" if len(selected) == 1 else "A selected collection manifest"
        if error.code == structured_collections.MANIFEST_READ_REFUSED:
            raise PackError(
                "PACK_EXPORT_SELECTION_INVALID", f"{subject} exceeds the pack's file limit.",
                f"Shorten the manifest to {pack_format.MAX_PART_BYTES} bytes or less, or omit it.",
            ) from error
        raise PackError("PACK_EXPORT_SELECTION_INVALID", f"{subject} could not be read for export.",
                        "Use the exact vault path of a readable manifest within the pack's file limit.") from error
    for (_, part_id), (manifest, text) in zip(selected, manifests, strict=True):
        found.append(collection_part(part_id, manifest, text))
    return found


def collection_part(part_id: str, manifest: structured_collections.CollectionManifest, text: str) -> _Part:
    front, body, _block = yaml_text.frontmatter(text, strict=False)
    # Whoever exports, a pack carries no SQL view: install refuses one, and its statement and read set can name
    # what a collection the pack leaves out holds.
    front = sql_views.without_sql_views(front)
    return _Part(part_id, pack_format.KIND_COLLECTION, manifest.title, front, body, manifest.path, manifest.collection_id, schema=manifest.schema)


def _skills(root: Path, selected: Sequence[tuple[str, str]]) -> list[_Part]:
    found = []
    for position, (reference, part_id) in enumerate(selected, start=1):
        page = _exact_page(root, reference)
        if page is None or not vault_skills.is_skill_file(page):
            raise _unavailable_part(f"skill selection {position}")
        try:
            data, _guard = vault.read_bounded_guarded_bytes(root, page, limit=pack_format.MAX_PART_BYTES)
        except vault.PathGuardError as error:
            raise _unavailable_part(f"skill selection {position}") from error
        _require_part_release(root, page, data, f"skill selection {position}")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise PackError("PACK_EXPORT_SELECTION_INVALID", f"Skill selection {position} needs UTF-8 text.",
                            "Save the selected skill as UTF-8, then export again.") from error
        found.append(skill_part(part_id, reference, page, text, position))
    return found


def skill_part(part_id: str, reference: str, page: str, text: str, position: int) -> _Part:
    """The part that the skill at ``page`` makes. ``position`` is its place in the caller's own list."""
    front, body, _block = yaml_text.frontmatter(text, strict=False)
    identity = next((memory_refs.normalize_id(front[key]) for key in memory_refs.IDENTITY_KEYS if key in front), None)
    ref_identity = memory_refs.parse_memory_ref(vault.split_wikilink_target(reference)[0])
    if ref_identity is not None and ref_identity != identity:
        raise PackError("PACK_EXPORT_SELECTION_INVALID", f"Skill selection {position} no longer matches its reference.",
                        "Select the skill by the exact vault path of its skill page.")
    return _Part(part_id, pack_format.KIND_SKILL, str(front.get("name") or ""), dict(front), body, page, identity)


# No file name: the reply hides the name of a withheld page, so this text would differ from the one for a missing page.
_SKILL_FIX = "Give the exact vault path of the skill's own page, within the pack's limits, or omit the skill."


def _unavailable_part(subject: str, fix: str = _SKILL_FIX) -> PackError:
    # One text for a missing and a withheld page: the place in the caller's own list says which one, and no more.
    return PackError("PACK_EXPORT_SELECTION_UNAVAILABLE", f"{subject} is unavailable for export.",
                     fix)


def _require_part_release(root: Path, page: str, data: bytes, subject: str, fix: str = _SKILL_FIX) -> None:
    level = egress.release_level_for(root, page, page_snapshot=data, require_unstripped=True, record=False)
    if level != egress.LEVEL_FULL:
        raise _unavailable_part(subject, fix)


def _vocabulary(root: Path, selected: Mapping[str, Sequence[str]]) -> list[_Part]:
    def authorize_overlay(path: str, text: str) -> None:
        _require_part_release(root, path, text.encode("utf-8"), "the selected vocabulary",
                              "Omit the vocabulary from the selection.")

    found = []
    # A rejected registry name or key can still look like a vault path to terminal redaction.
    for registry_position, (name, keys) in enumerate(selected.items(), start=1):
        try:
            spec = vocabularies.registry_spec(name)
        except registry.RegistryError as error:
            raise PackError("PACK_EXPORT_SELECTION_INVALID", f"Vocabulary selection {registry_position} names an unknown registry.",
                            "Name a registry such as relations.") from error
        entries = registry.load(spec, root, authorize_overlay=authorize_overlay).entries
        found.append(vocabulary_part(name, keys, entries))
    return found


def vocabulary_part(name: str, keys: Sequence[str], entries: Mapping[str, registry.Entry]) -> _Part:
    upserts = {}
    for key_position, key in enumerate(keys, start=1):
        entry = entries.get(key)
        # A shipped key exists in every vault already, so a pack that carried it would only collide.
        if entry is None or entry.origin != "vault" or entry.status != "active":
            raise PackError("PACK_EXPORT_SELECTION_INVALID", f"Key {key_position} for the {name} registry is unavailable for export.",
                            "Choose an active key added by this vault. Skip shipped keys.")
        upserts[key] = {item: value for item, value in entry.as_dict().items() if item not in {"key", "status", "origin", "replaced_by"}}
    return _Part("", pack_format.KIND_VOCABULARY, name, registry=name, entries=upserts)


def _name_parts(parts: list[_Part]) -> None:
    """Give each part its id and its file. A part without a chosen id takes a slug of its title, numbered when it repeats."""
    taken = [part.id for part in parts if part.id]
    if len(set(taken)) != len(taken):
        raise PackError("PACK_EXPORT_SELECTION_INVALID", "two selected parts share an id.", "Give each selected part its own id.")
    taken_set = set(taken)
    for part in parts:
        if part.id:
            continue
        stem = _NOT_SLUG.sub("-", part.title.casefold()).strip("-") or part.kind
        part.id, number = stem, 1
        while part.id in taken_set:
            number += 1
            part.id = f"{stem}-{number}"
        taken_set.add(part.id)
    for part in parts:
        part.file = {
            pack_format.KIND_COLLECTION: f"collections/{part.id}.md",
            pack_format.KIND_SKILL: f"skills/{part.id}/{pack_format.SKILL_FILE_NAME}",
            pack_format.KIND_VOCABULARY: f"vocabulary/{part.id}.yaml",
        }[part.kind]


# --- symbols and text ------------------------------------------------------------------------------------------------


def _exact_page(root: Path, reference: str, *, selected_paths: Mapping[str, _Part] | None = None) -> str | None:
    """Find one current path without walking pages. Callers verify full refs against the selected bytes."""
    page, _anchor = vault.split_wikilink_target(reference)
    try:
        if memory_refs.parse_memory_ref(page):
            return memory_refs.owner_without_walk(root, page)
        resolved = memory_refs.resolve_identifier_read_only(root, page)
        spellings = page_names.path_spellings(resolved)
        if selected_paths is not None and selected_paths.keys().isdisjoint(spellings):
            return None
        return next((path for path in spellings
                     if not reserved_paths.classify_logical(path).blocked and read.holds_file(root, path)), None)
    except (OSError, ValueError, OpError, memory_refs.ReferenceError):
        return None


def _linked_reference_ids(parts: list[_Part]) -> Iterator[str]:
    for part in parts:
        for page in symbols.document_targets(part.front, part.body):
            if identity := memory_refs.parse_memory_ref(page):
                yield identity
        if part.kind == pack_format.KIND_COLLECTION and isinstance(method := symbols.method_value(part.front), str):
            page, _anchor = vault.split_wikilink_target(method)
            if identity := memory_refs.parse_memory_ref(page):
                yield identity


def _part_finder(root: Path, parts: list[_Part]) -> Callable[[str], str | None]:
    """What finds the id of the selected part that the page of a link names, in the vault as it is now."""
    by_identity = {part.identity: part.id for part in parts if part.identity}
    pages = {part.page: part for part in parts if part.page}
    try:
        # Resolve selected full refs together so repeated links do not reopen the ownership view.
        indexed = memory_refs.owners_by_id_without_walk(root, by_identity.keys() & _linked_reference_ids(parts)) or {}
    except (OSError, ValueError, OpError, memory_refs.ReferenceError):
        indexed = {}

    @cache
    def part_of(page: str) -> str | None:
        # A selected name is no proof of a link's owner. Only exact paths and verified full refs can travel.
        identity = memory_refs.parse_memory_ref(page)
        if identity is None:
            target = _exact_page(root, page, selected_paths=pages)
        else:
            owners = indexed.get(identity, ())
            target = owners[0] if len(owners) == 1 else None
        selected = pages.get(target) if target is not None else None
        return selected.id if selected is not None and (identity is None or identity == selected.identity) else None

    return part_of


def _symbolise(parts: list[_Part], part_of: Callable[[str], str | None]) -> list[Finding]:
    """Write each part's text with symbols for the selected parts; the findings are what names a part outside the selection."""
    by_identity = {part.identity: part.id for part in parts if part.identity}

    def identity_of(value: str) -> str | None:
        return by_identity.get(memory_refs.parse_memory_ref(value) or memory_refs.normalize_id(value) or "")

    def method_of(value: str) -> str | None:
        page, _anchor = vault.split_wikilink_target(value)
        return part_of(page)

    findings: list[Finding] = []
    for part in parts:
        if part.kind == pack_format.KIND_VOCABULARY:
            part.text = _dump({pack_format.UPSERT: part.entries})
            continue
        front = {key: value for key, value in part.front.items() if key not in pack_format.SYSTEM_KEYS}
        if part.kind == pack_format.KIND_COLLECTION:
            front.pop(pack_format.STORAGE_KEY, None)
            front, unresolved = symbols.symbolise_manifest(front, identity_of, method_of)
            findings += [_outside_manifest(part, where, value) for where, value in unresolved]
        else:
            front.pop(pack_format.STATUS_KEY, None)

        front = _symbolise_fields(part, front, part_of, findings)
        body, links = symbols.symbolise_prose(part.body, part_of)
        findings += [_outside_link(part, f"body line {line}", page) for line, page in links]
        part.front, part.body = front, body
        part.text = symbols.render_document(front, body, {})
    return findings


def _symbolise_fields(part: _Part, front: dict[str, Any], part_of: Callable[[str], str | None], findings: list[Finding]) -> dict[str, Any]:
    def field_links(where: str, value: str) -> str:
        result, outside = symbols.symbolise_prose(value, part_of)
        findings.extend(_outside_link(part, where, page) for _line, page in outside)
        return result

    return symbols.map_prose(front, field_links)


def _outside_manifest(part: _Part, where: str, value: str) -> Finding:
    if where == "capture.method":
        return Finding(REFUSED, "method_outside", part.id, where, value,
                       "Add the skill to the export, use its exact vault path, or remove capture.method from the manifest.")
    return Finding(REFUSED, "reference_outside", part.id, where, value,
                   "Add the referenced collection to the export, or remove the reference from the field.")


def _outside_link(part: _Part, where: str, page: str) -> Finding:
    return Finding(REFUSED, "link_outside", part.id, where, page,
                   "Use an exact vault path to a selected part, include that part in the export, or remove the link.")


def _manifest(pack_id: str, version: str, title: str, description: str, parts: list[_Part], capabilities: tuple[pack_format.Capability, ...]) -> dict[str, Any]:
    entries = []
    for part in parts:
        entry: dict[str, Any] = {"id": part.id, "kind": part.kind, "file": part.file}
        if part.kind == pack_format.KIND_VOCABULARY:
            entry["registry"] = part.registry
        else:
            entry["path"] = part.path
        entries.append(entry)
    manifest: dict[str, Any] = {"pack_format": pack_format.FORMAT_VERSION, "id": pack_id, "version": version,
                                "title": title, "description": description, "parts": entries}
    if capabilities:
        manifest["capabilities"] = [item.as_dict() for item in capabilities]
    return manifest


def _dump(document: Mapping[str, Any]) -> str:
    return yaml_text.dump(document)


# --- findings --------------------------------------------------------------------------------------------------------


def _vocabulary_findings(root: Path, parts: list[_Part]) -> list[Finding]:
    """A relation that this vault added, that a selected collection's link field uses, and the selection lacks."""
    spec = relation_registry.SPEC
    carried = {key for part in parts if part.registry == spec.name for key in part.entries}
    vault_only = {key for key, entry in registry.load(spec, root).entries.items() if entry.origin == "vault"}
    found = []
    for part in parts:
        if part.kind != pack_format.KIND_COLLECTION:
            continue
        for declaration in structured_collections.declared_links(part.schema):
            if declaration.relation in vault_only and declaration.relation not in carried:
                found.append(Finding(REFUSED, "vocabulary_outside", part.id, f"item_schema.fields.{declaration.path[0]}.relation", str(declaration.relation),
                                     f"Add {declaration.relation} to the {spec.name} vocabulary selection, or give the field a shipped relation."))
    return found


def _checks(
    root: Path, parts: list[_Part], manifest: Mapping[str, Any], name_check: Callable[[Path, list[Text]], export_checks.NameCheck],
) -> list[Finding]:
    texts = list(export_checks.frontmatter_texts(PACK_PART, manifest))
    found: list[Finding] = []
    for part in parts:
        if part.kind == pack_format.KIND_VOCABULARY:
            texts += export_checks.frontmatter_texts(part.id, part.entries)
            continue
        texts += export_checks.frontmatter_texts(part.id, part.front)
        found += export_checks.sensitivity_marks(part.id, part.front)
        texts.append(Text(part.id, "body", part.body))
        if part.kind == pack_format.KIND_COLLECTION:
            found += export_checks.view_literals(part.id, part.front)
    names = name_check(root, texts)
    found += export_checks.check_texts(root, texts, names)
    unchecked = export_checks.owner_unchecked(names)
    return [*found, *([unchecked] if unchecked else [])]


# --- the result and the write ----------------------------------------------------------------------------------------


def _write(root: Path, pack_id: str, version: str, data: bytes, to: str | None) -> dict[str, Any]:
    rel = record_mod.export_rel(pack_id, version)
    # The local target is checked before the vault write, so a refused path leaves nothing written.
    target = None if to is None else _local_target(root, Path(to).expanduser(), f"{pack_id}-{version}.zip")
    try:
        try:
            previous = reserved_paths.inspect_generic_file(root, rel)
        except reserved_paths.ReservedPathLeafError as error:
            if error.code != "MISSING":
                raise
            previous = None
    except (OSError, reserved_paths.ReservedPathLeafError) as error:
        raise _write_refusal(rel, error) from error
    try:
        # Keep the last export until the complete replacement is ready to publish.
        reserved_paths.publish_generic_bytes(root, rel, data, expected_identity=previous,
                                             before_install=writer_lease.validate_active_write_fence, exact_leaf=True)
    except (OSError, reserved_paths.ReservedPathLeafError) as error:
        if isinstance(error, reserved_paths.ReservedPathLeafError):
            if error.code == "DESTINATION_ALIAS":
                raise PackError("PACK_EXPORT_WRITE_FAILED", "The export name matches an existing file with a different spelling.",
                                "Use a version that gives the ZIP a distinct name.") from error
            if error.code == "DESTINATION_CHANGED":
                raise PackError("PACK_EXPORT_WRITE_FAILED", "The export destination changed before the ZIP was written.",
                                "Check the export folder, then repeat pack.export.") from error
        try:
            observed = reserved_paths.read_generic_bytes(root, rel, max_bytes=pack_format.MAX_ZIP_BYTES)
        except reserved_paths.ReservedPathLeafError as unreadable:
            if unreadable.code == "MISSING" and previous is None:
                raise _write_refusal(rel, error) from error
            return {"path": rel, "written": None, "durability": "unknown"}
        if observed.identity == previous:
            raise _write_refusal(rel, error) from error
        visible = observed.data == data
        if visible:
            writer_lease.mark_active_mutation_committed()
        return {"path": rel, "written": True if visible else None, "durability": "unknown"}
    writer_lease.mark_active_mutation_committed()
    written: dict[str, Any] = {"path": rel}
    if target is not None:
        try:
            with open(target, "xb") as out:
                out.write(data)
        except OSError as error:
            raise PackError("PACK_EXPORT_PATH_INVALID", f"{target} cannot be written ({error.strerror or error}); the vault holds the zip at {rel}.",
                            "Pass a path in a folder that exists and that you may write to.") from error
        written["local_path"] = str(target)
    return written


def _write_refusal(rel: str, error: Exception) -> PackError:
    return PackError("PACK_EXPORT_WRITE_FAILED", f"The zip could not be published at {rel} ({error}).",
                     "Check the export folder, then repeat pack.export.")


def _local_target(root: Path, target: Path, name: str) -> Path:
    """The file a local export writes: a directory takes the zip under its name, and an existing file is never overwritten."""
    resolved = (target / name if target.is_dir() else target).resolve()
    if resolved.is_relative_to(root.resolve()):
        raise PackError("PACK_EXPORT_PATH_INVALID", f"{resolved} is inside the vault.",
                        "Pass a path outside the vault; the vault already holds the zip at its export path.")
    if resolved.exists():
        raise PackError("PACK_EXPORT_PATH_INVALID", f"{resolved} exists.", "Pass a path that does not exist, or the folder to write into.")
    return resolved


def _result(
    status: str, findings: list[Finding], parts: list[_Part], outcome: str, *,
    files: Mapping[str, bytes] | None = None, written: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The outcome first, then what to fix or accept, what the check leaves unread, and the parts; sizes ride in diagnostics."""
    result: dict[str, Any] = {
        "outcome": outcome, "status": status, "written": status == WRITTEN,
        "refused": [item.as_dict() for item in findings if item.effect == REFUSED],
        "listed": [item.as_dict() for item in findings if item.effect == LISTED],
        "not_covered": list(export_checks.NOT_COVERED),
        **(written or {}),
        "parts": [{"id": part.id, "kind": part.kind, "from": part.page or part.registry} for part in parts],
    }
    if files is not None:
        result["diagnostics"] = {"files": {name: len(content) for name, content in sorted(files.items())}}
    return result
