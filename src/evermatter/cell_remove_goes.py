"""What the removal of an item takes, as the input of the carry and as a list of ids (OpenSpec
remove-item-from-cloud-cell, task 3).

`settle` takes what `cell_remove_places.find` found and the ids that the owner answered with "it goes". It asks the
carry what it would drop or clear, and checks that each of those is on the list, so the list rests on what the carry
does and not on the answers alone. Three things are not on the list, and the owner's part says so in words: saved
replies, served context and the records of recent saves, what the new cell builds again, and the working files of the
service. The entries about the item in other state and on listing pages are parts of the item.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from enum import StrEnum
from types import MappingProxyType

from . import (
    cell_remove_carry,
    cell_remove_listing,
    cell_remove_rebuilt,
    originals,
    state_families,
    voice_profiles,
)
from .cell_remove_carry import Code, Examined, Folders, Place, Removal
from .cell_remove_places import (
    EarlierRestore,
    Findings,
    ImportedCollection,
    LineIds,
    Occurrence,
    PlaceKind,
    VoiceProfile,
)
from .cell_remove_set import Cell, Kind, PlanRefused, Refusal, fields_of
from .collection_store import derived_rows
from .collection_store.connection import STORE_FILENAME
from .state_families import Tree

_STORE = Place(Tree.STATE, STORE_FILENAME)
_DERIVED = Place(Tree.STATE, derived_rows.FILENAME)
_VOICES = Place(Tree.STATE, voice_profiles.FILENAME)
#: What the store keeps of the imports of a derived collection. Its page, its fields and its mappings stay.
# nosemgrep: ep-word-set -- table names that the store schema fixes.
_IMPORT_TABLES = frozenset({"import_jobs", "import_members", "import_rejections", "rollup_buckets", "rollup_members"})


class Also(StrEnum):
    """What goes or gets less, and is neither a part of the item nor a copy that the owner was asked about."""

    COPIED_WORDS = "copied-words"
    COLLECTION = "collection"
    VOICE_PROFILE = "voice-profile"
    EARLIER_RESTORE = "earlier-restore"


@dataclass(frozen=True, slots=True)
class Going:
    """One thing that the new volume lacks or holds with less in it."""

    id: str
    kind: Kind | PlaceKind | Also
    #: Empty for the tree of an earlier restore, which lies beside the account.
    places: tuple[Place, ...]


@dataclass(frozen=True, slots=True)
class Settled:
    """The removal that the answers so far give. `cell_remove_carry.carry` takes `removal`."""

    removal: Removal
    #: The list of what goes, in the order of its ids. Each id is of a single thing and never of a group.
    goes: tuple[Going, ...]
    #: Places that stay and name a copy that the owner let go. They do not name the item.
    also_named: tuple[Place, ...]
    #: Why the state cannot be carried, by the codes of the carry.
    blockers: Mapping[Code, tuple[Place, ...]]


def settle(folders: Folders, findings: Findings, code: bytes, goes: Collection[str] = ()) -> Settled:
    """The removal for these answers. `goes` holds whole ids of single places, of collections and of voice profiles.

    Raises `ValueError` for an id that the findings do not have or that cannot go, and `PlanRefused` when the carry
    would drop something that is not on the list.
    """
    first = removal(folders, findings, goes)
    examined = cell_remove_carry.examine(folders, first, owners_files=True)
    also_named = tuple(sorted(examined.blockers.pop(Code.NAMES_ITEM, ())))
    found = tuple(sorted(_list(folders, findings, LineIds(code, findings.item.digest), set(goes)), key=lambda each: each.id))
    _check_listed(findings, first, examined, found)
    return Settled(
        replace(first, stays=first.stays | frozenset(also_named)), found, also_named,
        MappingProxyType({reason: tuple(sorted(places)) for reason, places in examined.blockers.items()}),
    )


def removal(folders: Folders, findings: Findings, goes: Collection[str] = ()) -> Removal:
    """What the carry takes for these answers. Everything that the owner did not let go stays as it is."""
    chosen = _chosen(findings, goes)
    places = {*findings.item_state, *findings.answers, *findings.item.other_places()}
    places |= {place for files in findings.bundles.values() for place in files}
    cut = dict(findings.cut)
    restores = []
    for each in chosen:
        if isinstance(each, Occurrence):
            places.update(each.goes)
            restores += [each.restores] if each.restores else []
            for entry in each.entries:
                cut[entry.file] = (*cut.get(entry.file, ()), entry)
    empty = [each for each in chosen if isinstance(each, ImportedCollection)]
    places.update(_rows_of(folders, empty))
    rows = dict(findings.rows)
    if empty:
        rows |= cell_remove_rebuilt.emptied(folders, {each.collection_id for each in empty})[1]
    pages = findings.item.paths() | {place.path for place in places if place.tree is Tree.VAULT}
    changed = dict(findings.changed)
    with cell_remove_carry.layout_of(folders.vault), Cell(folders) as cell:
        for path, entries in cut.items():
            text = cell.body(path).decode("utf-8")
            changed[Place(Tree.VAULT, path)] = cell_remove_listing.without(text, entries).encode("utf-8")
        for path in restores:
            # A page that also changes gets its new bytes, and the edit in its file ends either way.
            changed.setdefault(Place(Tree.VAULT, path), cell.body(path))
        stored = _stored_names(cell, pages)
    voices = {each.name for each in chosen if isinstance(each, VoiceProfile)}
    if voices:
        kept = {name: profile for name, profile in voice_profiles.load_store(folders.state / _VOICES.path).items()
                if name not in voices}
        changed[_VOICES] = voice_profiles.encoded(kept)
    counted, counts = cell_remove_rebuilt.save_counts(folders, places)
    places |= counted
    rows |= counts
    unprotected, released = cell_remove_rebuilt.released_media(folders, pages | findings.earlier_names, stored)
    places |= unprotected
    going = frozenset(place for place in places if place.tree is not Tree.VAULT)
    stays = {mention.place for mention in findings.mentions} | findings.imported
    stays |= {place for each in findings.occurrences() for place in each.places}
    return Removal(
        pages=frozenset(pages), names=findings.earlier_names, phrases=findings.phrases,
        identities=findings.item.identities, going=going,
        # The carry takes a database that the service did not write as one file.
        stays=frozenset(place if state_families.is_database(place.tree, place.path) else Place(place.tree, place.path)
                        for place in stays) - going,
        changed=MappingProxyType({place: body for place, body in changed.items()
                                  if place.tree is not Tree.VAULT or place.path not in pages}),
        rows=MappingProxyType({place: values for place, values in rows.items() if place not in going}),
        added=MappingProxyType(released),
    )


def _stored_names(cell: Cell, pages: Collection[str]) -> set[str]:
    """The names in the media store that the pages among these files give."""
    names, unread = set(), []
    for path in sorted(pages):
        if not path.casefold().endswith(".md") or path not in cell.sizes:
            continue
        pointer = (fields_of(cell.body(path)) or {}).get("stored_object")
        if (reference := originals.stored_reference(pointer)) is not None:
            names.add(reference.object)
        elif pointer is not None:
            unread.append(Place(Tree.VAULT, path))  # Its stored file would stay for good, and nobody would know.
    if unread:
        raise PlanRefused({Refusal.UNREADABLE: unread})
    return names


def _chosen(findings: Findings, goes: Collection[str]) -> list[Occurrence | ImportedCollection | VoiceProfile]:
    """What these ids name. The id of a group names nothing here, because a group never goes."""
    known: dict[str, Occurrence | ImportedCollection | VoiceProfile] = {
        each.id: each for each in (*findings.occurrences(), *findings.collections, *findings.voices)}
    chosen = []
    for name in sorted(set(goes)):
        each = known.get(name)
        if each is None:
            raise ValueError("no single place has this id")
        if isinstance(each, Occurrence) and not each.can_go or isinstance(each, ImportedCollection) and not each.can_empty:
            raise ValueError("this place cannot go")
        chosen.append(each)
    return chosen


def _rows_of(folders: Folders, collections: Iterable[ImportedCollection]) -> Iterator[Place]:
    """Every row and page that an emptied collection loses: its rows, what the store and the file of derived rows hold
    about its imports and totals, and what the service makes again from the rest."""
    ids = {each.collection_id for each in collections}
    if not ids:
        return
    yield from sorted(cell_remove_rebuilt.emptied(folders, ids)[0])
    nothing = Removal(pages=frozenset())
    with cell_remove_carry.layout_of(folders.vault), closing(Cell(folders)) as cell:
        jobs = {job for job, collection in cell.query("import_jobs", "SELECT job_id, collection_id FROM import_jobs")
                if collection in ids}
        totals = {number for number, collection in cell.query(
            "rollup_definitions", "SELECT rollup_id, collection_id FROM rollup_definitions") if collection in ids}
    prefixes = tuple(map(derived_rows.tables_prefix, sorted(ids)))
    for place in (_STORE, _DERIVED):
        if not (folders.state / place.path).is_file():
            continue
        for row, values in cell_remove_carry.rows_that_stay(folders.state, place, nothing):
            if place == _STORE and row.table not in _IMPORT_TABLES:
                continue
            if (values.get("collection_id") in ids or values.get("job_id") in jobs
                    or values.get("rollup_id") in totals or row.table.startswith(prefixes)):
                yield row


def _list(folders: Folders, findings: Findings, ids: LineIds, goes: Collection[str]) -> Iterator[Going]:
    for member in findings.item.members:
        place = member.place
        yield Going(ids.of(member.kind, [place.tree, place.path, place.table, place.row], member.sha256), member.kind, (place,))
    for path, body in findings.item.cleared.items():
        yield Going(ids.of(Also.COPIED_WORDS, [path], hashlib.sha256(body).hexdigest()), Also.COPIED_WORDS,
                    (Place(Tree.VAULT, path),))
    for run, places in findings.bundles.items():
        sums = [cell_remove_carry.sha256_of(folders.vault / place.path) for place in places]
        yield Going(ids.of(PlaceKind.UNDO_BUNDLE, [run], json.dumps(sums)), PlaceKind.UNDO_BUNDLE, places)
    for each in _chosen(findings, goes):
        if isinstance(each, Occurrence):
            page = (Place(Tree.VAULT, each.restores),) if each.restores else ()
            yield Going(each.id, each.kind, tuple(dict.fromkeys((*(each.goes or each.places), *page))))
        elif isinstance(each, ImportedCollection):
            yield Going(each.id, Also.COLLECTION, tuple(_rows_of(folders, [each])))
        else:
            yield Going(each.id, Also.VOICE_PROFILE, (_VOICES,))
    for tree in findings.earlier_restores:
        yield _restore(tree)


def _restore(tree: EarlierRestore) -> Going:
    return Going(tree.id, Also.EARLIER_RESTORE, ())


def _check_listed(findings: Findings, wanted: Removal, examined: Examined, goes: Iterable[Going]) -> None:
    """Refuse when the carry drops or clears something that nobody listed."""
    listed = {*findings.item_state, *findings.answers, *(place for each in goes for place in each.places)}
    # A count that reaches zero goes with the saves that it counted.
    listed |= {place for place in wanted.going if place.table in cell_remove_rebuilt.COUNTS}
    # A row of the store that no answer named goes because its page does, and that page is listed.
    missing = [place for place in examined.gone if place not in listed and not (
        place.table and Place(place.tree, place.path) == _STORE and place not in wanted.going)]
    cut = {Place(Tree.VAULT, path) for path in findings.cut}
    missing += [place for place in wanted.changed if place not in listed | cut | findings.changed.keys()]
    if missing:
        raise PlanRefused({Refusal.NOT_LISTED: missing})
