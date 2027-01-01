"""Whether a save exported the pack that its caller chose, and nothing else of the vault (design D12).

An export reads the pages that its caller chose and writes one zip. Python's own functions make the pack again, from the text that
each page had at the save, and with it everything that the caller has to be told before the pack leaves the vault: names,
addresses, marks of sensitivity. A part too many, a lost byte and a finding that nobody told the caller all show so.

The store holds nothing of an export. The journal has the hash of its zip, and the next export of the same version replaces the
file. The audit then knows the reply, and not the bytes.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import (
    access,
    entity_recurrence,
    entity_types,
    memory_refs,
    name_mentions,
    owner_identity,
    page_fields,
    page_names,
    record_governance,
    relation_registry,
    semantic_contract,
    vault,
    vault_skills,
)
from . import vocabulary as vocabularies
from .collection_store import authority
from .domain_packs import export, export_checks, operations, record, source
from .domain_packs import format as pack_format
from .domain_packs.errors import PackError
from .governance import policy
from .save_audit import Order
from .save_audit_names import SETTINGS_CHANGED, TARGET, Names
from .save_audit_others import OTHER_PAGE
from .save_audit_pages import PYTHON_REFUSES, Unsettled, Wrong
from .save_audit_saves import Save, made_ms
from .save_audit_scopes import Scopes
from .structured_collections import CollectionError
from .vocabulary import registry

#: The zip does not stand where the pack and its version put it, or the journal names no file there.
OTHER_PLACE = "pack.place:not_as_asked"
#: The files of the zip: one that nobody chose, one that is not there, other bytes in a part or in the pack's own file.
PART_UNASKED, PART_MISSING = "pack.part:not_asked", "pack.part:missing"
PART_TEXT, PACK_FILE_TEXT = "pack.part:text", "pack.file:text"
#: What was journalled for the zip is no zip that a pack can be read from.
UNREADABLE = "pack:unreadable"
#: The reply says something else of the pack than it holds.
SAID = "reply.pack:value"
#: The reply lacks something that the caller had to be told, or names what is not there: of the texts, or of whom they name.
OTHER_FINDINGS, OTHER_NAMES = "reply.listed:value", "reply.names:value"
#: The caller had not accepted something that the reply lists, so Python would have written nothing.
NOT_ACCEPTED = "request:not_accepted"
#: A page went into the pack that the rules of the vault keep from its caller.
WITHHELD = "pack.part:withheld"
#: Why a part of the save cannot be judged: another export replaced the zip, the rules that say who may read a page are others
#: now, or the pages from which the check knows its names changed since, or were not all in its index.
REPLACED, ACCESS, NAMES = "pack_replaced", "access_rules", "names"

#: How long an export can have worked before it read a collection, in seconds.
_LASTS = 60.0
#: The findings of the check for names, and those that say that it could not finish.
_UNCHECKED = frozenset({"owner_unchecked", "names_unchecked"})  # nosemgrep: ep-word-set -- the closed finding kinds of export_checks
_OF_NAMES = _UNCHECKED | {"owner_name", "name"}


class Packs:
    """Judges the saves that export a pack."""

    def __init__(
        self, conn: sqlite3.Connection, order: Order | None, names: Names, left: Callable[..., str | None],
        manifest: Callable[[str, str], Any],
    ) -> None:
        """``manifest`` parses the text of a collection's manifest at its path."""
        self._conn, self._order, self._names, self._left, self._manifest = conn, order, names, left, manifest
        self._root = None if order is None else Path(order.vault)

    def export(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        if revision is None or self._root is None:
            raise Unsettled("revision_unknown")
        if save.moved or save.beside is not None:
            yield OTHER_PAGE
        pack, selection, at = args.get("pack"), args.get("selection"), made_ms(save.token) / 1000
        try:
            operations.require_selection(pack, selection)
            pack_format.check_identity(pack, selection["version"])
            parts, read, findings, files = self._made(pack, selection, revision, at)
        except (PackError, CollectionError, registry.RegistryError, vault.FrontmatterError) as refusal:
            raise Wrong(PYTHON_REFUSES) from refusal
        place = record.export_rel(pack, selection["version"])
        if save.path != place or place not in save.originals:
            yield OTHER_PLACE
        wanted = export._result(  # noqa: SLF001 - the reply that Python gives
            export.WRITTEN, [], parts, "", files=files, written={"path": place})
        if any(save.leaf.get(name) != value for name, value in wanted.items() if name not in ("outcome", "listed")):
            yield SAID
        told = [item for item in save.leaf.get("listed") or () if isinstance(item, dict)]
        if {item.get("id") for item in told} - {*(args.get("accept") or ())}:
            yield NOT_ACCEPTED
        yield from self._findings(told, findings, revision, at, left)
        yield from self._seen(read, at, left)
        yield from self._zipped(str(save.path), save.originals.get(str(save.path)), files, left)

    # --- the pack that the request makes ------------------------------------------------------------------------------

    def _made(
        self, pack: str, selection: Mapping[str, Any], revision: int, at: float,
    ) -> tuple[list[Any], list[str], list[export_checks.Finding], dict[str, bytes]]:
        """The parts, the pages that they come from, what the checks find in them, and the files of the zip."""
        asked = export.chosen(*(selection.get(name) for name in ("collections", "skills", "vocabulary", "capabilities")))
        read: list[str] = []
        parts = [
            *(self._collection(reference, part_id, at, read) for reference, part_id in asked.collections),
            *(self._skill(reference, part_id, position, revision, read)
              for position, (reference, part_id) in enumerate(asked.skills, start=1)),
            *(self._vocabulary(name, keys, revision, at, read) for name, keys in asked.vocabulary.items()),
        ]
        if asked.collections and not self._is_as_it_was(relation_registry.SPEC, revision, at, absent=True):
            raise Unsettled(SETTINGS_CHANGED)  # the relations that the vault itself added may be others now
        manifest, findings = export.drafted(
            self._root, parts, pack, selection["version"], selection["title"], selection["description"], asked.capabilities,
            part_of=self._finder(parts), name_check=lambda _root, _texts: self._names_then())
        files = export.written_files(manifest, parts)
        if not any(item.effect == export_checks.REFUSED for item in findings):
            pack_format.read_zip(source.zip_bytes(files))
        return parts, read, findings, files

    def _collection(self, reference: str, part_id: str, at: float, read: list[str]) -> Any:
        owned = [{"collection_id": each, "manifest_path": path}
                 for each, path in self._conn.execute("SELECT collection_id, manifest_path FROM collections")]
        if (entry := authority.selected_entry(self._root, {"collections": owned}, reference)) is None:
            raise Unsettled(TARGET)
        path = entry["manifest_path"]
        read.append(path)
        text = self._declared(entry["collection_id"], at)
        manifest = record_governance.require_records_profile(self._manifest(path, text), "inspect")
        return export.collection_part(part_id, manifest, text)

    def _declared(self, collection: str, at: float) -> str:
        """The manifest that the collection had at the save, begun ``at`` that moment. Each version of it is kept."""
        texts: set[str] = set()
        for text, since in self._conn.execute(
                "SELECT m.manifest_text, coalesce(unixepoch(t.committed_at), 0) FROM collection_manifests AS m JOIN txns AS t USING (txn_id) "
                "WHERE m.collection_id = ? ORDER BY m.manifest_version DESC", (collection,)):
            if since <= at + _LASTS:
                texts.add(text)
            if since < at - 1:  # the store has whole seconds
                break
        if len(texts) != 1:
            raise Unsettled("changed_since")
        return texts.pop()

    def _skill(self, reference: str, part_id: str, position: int, revision: int, read: list[str]) -> Any:
        named, _anchor = vault.split_wikilink_target(reference)
        identity = memory_refs.parse_memory_ref(named)
        page = self._names.by_identity.get(identity) if identity is not None else self._exact(named)
        if page is None:
            raise Unsettled(TARGET)
        if not vault_skills.is_skill_file(page):
            raise Wrong(PYTHON_REFUSES)
        read.append(page)
        return export.skill_part(part_id, reference, page, self._text(page, revision), position)

    def _vocabulary(self, name: str, keys: Sequence[str], revision: int, at: float, read: list[str]) -> Any:
        spec = vocabularies.registry_spec(name)
        if not self._is_as_it_was(spec, revision, at, absent=False):
            raise Unsettled(SETTINGS_CHANGED)
        read.append(self._overlay(spec))
        return export.vocabulary_part(name, keys, registry.load(spec, self._root).entries)

    def _text(self, page: str, revision: int) -> str:
        """The text that the page had when the store was at ``revision``."""
        held = self._conn.execute("SELECT revision, body FROM store_pages WHERE path = ?", (page,)).fetchone()
        if held is not None and held[0] <= revision:
            return held[1].decode("utf-8")
        (last,) = self._conn.execute(
            "SELECT max(revision) FROM store_audit WHERE path = ? AND revision <= ?", (page, revision)).fetchone()
        if (text := self._left(page, last)) is None:
            raise Unsettled("changed_since")
        return text

    def _exact(self, named: str, among: Mapping[str, Any] | None = None) -> str | None:
        """The page that ``named`` spells as a path, as `export._exact_page` finds it. ``among`` are pages known to stand."""
        try:
            spellings = page_names.path_spellings(memory_refs.resolve_identifier_read_only(self._root, named))
        except (ValueError, memory_refs.ReferenceError):
            return None
        return next((path for path in spellings if path in (among or ()) or self._conn.execute(
            "SELECT 1 FROM store_pages WHERE path = ?", (path,)).fetchone()), None)

    def _finder(self, parts: Iterable[Any]) -> Callable[[str], str | None]:
        """What finds the id of the part that the page of a link names, as `export._part_finder` does in the vault itself."""
        pages = {part.page: part for part in parts if part.page}
        owners = {part.identity: part for part in pages.values() if part.identity}

        def part_of(named: str) -> str | None:
            if (identity := memory_refs.parse_memory_ref(named)) is None:
                found = pages.get(self._exact(named, pages))
            elif (found := owners.get(identity)) is not None and self._names.by_identity.get(identity, found.page) is None:
                raise Unsettled(TARGET)  # a copy of the page has the same identity, and it may be a later one
            return None if found is None else found.id

        return part_of

    def _overlay(self, spec: registry.RegistrySpec) -> str:
        return spec.overlay(self._root).relative_to(self._root).as_posix()

    def _is_as_it_was(self, spec: registry.RegistrySpec, revision: int, at: float, *, absent: bool) -> bool:
        """Whether the vault's own entries of a registry are those of the save. ``absent`` is the answer where it has none."""
        path = self._overlay(spec)
        if self._conn.execute("SELECT 1 FROM store_audit WHERE path = ? AND revision > ?", (path, revision)).fetchone():
            return False
        return _is_older(self._root / path, at, absent=absent)

    # --- what the caller has to be told ---------------------------------------------------------------------------------

    def _findings(
        self, told: list[dict[str, Any]], findings: Iterable[export_checks.Finding], revision: int, at: float, left: list[str],
    ) -> Iterator[str]:
        """What sets the findings that the caller was ``told`` apart from those that Python's checks make of the same texts."""
        findings = list(findings)
        refused = {item.kind for item in findings if item.effect == export_checks.REFUSED}
        listed = [item.as_dict() for item in findings if item.effect == export_checks.LISTED]
        if refused - _OF_NAMES:
            yield PYTHON_REFUSES
        if _but_names(told) != _but_names(listed):
            yield OTHER_FINDINGS
        unchecked, wanted = ([item for item in each if item.get("kind") in _UNCHECKED] for each in (told, listed))
        is_owner_named = bool(refused & _OF_NAMES)
        is_silent = bool(wanted) and not unchecked  # the save claims a check for the owner's name, and there is no owner
        if not is_owner_named and not is_silent and _names(told) == _names(listed):
            return
        is_owner_known = all(item["found"] != owner_identity.UNKNOWN for item in wanted)
        if (unchecked == wanted or is_silent) and is_owner_known and self._are_names_as_they_were(revision, at):
            yield PYTHON_REFUSES if is_owner_named else OTHER_NAMES
        else:
            left.append(NAMES)

    def _names_then(self) -> export_checks.NameCheck:
        """The names for which Python looks in an exported text, from the pages of the store: those of the owner, and of each
        Entity of a type that can be the owner's. Python takes them from its indexes, which this process does not have."""
        prefix = entity_recurrence.entities_prefix()
        fronts = {path: json.loads(fields) for path, fields in self._conn.execute(
            "SELECT path, frontmatter_json FROM store_pages WHERE path > ? AND path < ? AND frontmatter_json IS NOT NULL",
            (prefix, f"{prefix[:-1]}0"))}
        types = semantic_contract.entity_type_registry(self._root)
        named = name_mentions.index_frontmatter(self._root, fronts.items()).names_by_path
        people = {path for path in named if types.carries_self_mark(str(fronts[path].get("entity_type") or ""))}
        index = name_mentions.index_spellings((path, named[path]) for path in sorted(people))
        marks = page_fields.identity_fields(self._root)
        marked = [path for path, front in fronts.items() if any(front.get(mark) is True for mark in marks)
                  and types.carries_self_mark(str(front.get("entity_type") or ""))]
        nobody = name_mentions.index_spellings(())
        if len(marked) != 1:
            state = owner_identity.UNKNOWN if marked else owner_identity.UNIDENTIFIED
            return export_checks.NameCheck(state, None, nobody, index, True)
        page, = marked
        (body,) = self._conn.execute("SELECT body FROM store_pages WHERE path = ?", (page,)).fetchone()
        names = (vault.display_title_from_bytes(body, page) or "", Path(page).stem,
                 *entity_recurrence.alias_values(fronts[page].get("aliases")))
        return export_checks.NameCheck(
            owner_identity.IDENTIFIED, page, name_mentions.index_spellings(((page, names),)), index, True)

    def _are_names_as_they_were(self, revision: int, at: float) -> bool:
        """Whether the store can read every page of an Entity, and none of them and no type of one changed after the save."""
        prefix = entity_recurrence.entities_prefix()
        among = (prefix, f"{prefix[:-1]}0")
        later = self._conn.execute("SELECT 1 FROM store_audit WHERE path > ? AND path < ? AND revision > ?", (*among, revision)).fetchone()
        plain = self._conn.execute("SELECT body FROM store_pages WHERE path > ? AND path < ? AND frontmatter_json IS NULL", among)
        return (later is None and all(_has_no_header(body) for (body,) in plain)
                and self._is_as_it_was(entity_types.SPEC, revision, at, absent=True))

    # --- what may leave the vault, and what did -------------------------------------------------------------------------

    def _seen(self, read: Iterable[str], at: float, left: list[str]) -> Iterator[str]:
        """Whether the vault lets its owner read every page that went into the pack."""
        scopes = Scopes(self._conn, self._root, Path(self._order.store))
        with scopes.deriving():
            is_open = scopes.reason is None and policy.load(self._root).empty
        if not is_open:
            left.append(ACCESS)  # the core exports nothing while such a rule stands, so it can be a later one
        elif any(vault.excluded_path(self._root, path) for path in read):
            if _is_older(access.access_config_path(self._root), at, absent=False):
                yield WITHHELD
            else:
                left.append(ACCESS)

    def _zipped(self, place: str, sha256: str | None, files: Mapping[str, bytes], left: list[str]) -> Iterator[str]:
        """What sets the zip that the save left at ``place`` apart from one of ``files``."""
        if sha256 is None:
            return
        try:
            zipped = self._root / place
            data = zipped.read_bytes() if zipped.stat().st_size <= pack_format.MAX_ZIP_BYTES else b""
        except OSError:
            data = b""
        if hashlib.sha256(data).hexdigest() != sha256:
            left.append(REPLACED)
            return
        try:
            packed = pack_format.files_of_zip(data)
        except PackError:
            yield UNREADABLE
            return
        if packed.keys() - files.keys():
            yield PART_UNASKED
        if files.keys() - packed.keys():
            yield PART_MISSING
        for name in sorted(files.keys() & packed.keys()):
            if files[name] != packed[name]:
                yield PACK_FILE_TEXT if name == pack_format.PACK_FILE else PART_TEXT


def _but_names(listed: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [item for item in listed if item.get("kind") not in _OF_NAMES]


def _names(listed: Iterable[Mapping[str, Any]]) -> Counter[tuple[Any, ...]]:
    """Whom the findings name, in which part and how often. Their place is that of the first one that the index led to."""
    return Counter({tuple(item.get(key) for key in ("part", "found", "of")): item.get("occurrences", 1)
                    for item in listed if item.get("kind") == "name"})


def _has_no_header(body: bytes) -> bool:
    """Whether a page for which the store holds no fields has none, as the index of a folder, and is not one that cannot be read."""
    try:
        return not vault.parse_frontmatter(body.decode("utf-8"))[0]
    except (UnicodeDecodeError, vault.FrontmatterError):
        return False


def _is_older(path: Path, at: float, *, absent: bool) -> bool:
    """Whether the file did not change after ``at``. ``absent`` is the answer where there is none."""
    try:
        return path.stat().st_mtime <= at
    except FileNotFoundError:
        return absent
    except OSError:
        return False
