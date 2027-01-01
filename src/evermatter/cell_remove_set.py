"""What one saved item is: every page and file that its removal takes (OpenSpec remove-item-from-cloud-cell, task 3).

`resolve` reads an account at rest and changes nothing. It gives the set of the item, or it raises `PlanRefused` with a
code and the places for each reason. The page-fields registry says what each pointer does
(`page_fields.ERASED_POINTERS`), and the code here branches on those values and never on the name of a field. A
container's members, a text's parts, a video's frames and an earlier extraction go with their page. A page of comments
goes with the last page that names it. A recording that copied a removed transcript stays without the copied words.

A page in the Trash is taken only as a proven copy: it has the reference of a page of the set and its own record names a
path that this page has or had, or an import receipt or a binding ties it to a page of the set. The same reference
alone ends the plan, and the same hash alone takes nothing. What cannot be decided is never decided here: a live page
with an unclear link ends the plan, and an unclear copy is given back in `unsure`, for the owner to answer.

Every page is read once, one at a time. Of a page only its path, its id and its links stay in memory, so the work grows
with the number and size of the pages, and the memory with their number. An original is hashed only when its size is
that of an original of the item.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import sqlite3
from bisect import bisect_left
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from . import (
    cell_remove_carry,
    compiled_history,
    context_refs,
    indexes,
    memory_refs,
    note_types,
    originals,
    page_fields,
    page_lineage,
    relayout_record,
    reserved_paths,
    trash_metadata,
    unicode_forms,
)
from .cell_remove_carry import Folders, Place
from .collection_store.connection import STORE_FILENAME
from .kbdir import managed_relative, managed_split
from .state_families import Tree
from .vault_store import mode, ownership

#: The keys by which an earlier extraction names the page that replaced it, and by which that page lists it.
#: `prior_extraction` fixes both.
_SUPERSEDED_BY, _PRIOR_EXTRACTIONS = "superseded_by", "prior_extractions"
#: What a page says in place of text that it copied: its own text is still to be made.
_TEXT_PENDING = ("extracted_by: pending", "processing_state: pending")
_TRASH_RECORD = trash_metadata.METADATA_SUFFIX
#: The number that a second export of one day gets before its ending (`vault_store.held`).
_EXPORT_NUMBER = re.compile(r"\.\d+(?=(\.[^./]+)?$)")


class Kind(StrEnum):
    """Why a page, a file or a row belongs to the item."""

    ITEM = "item"
    PART = "part"
    COMMENTS = "comments"
    COPIED_TEXT = "copied-text"
    ORIGINAL = "original"
    COMPANION = "companion"
    HISTORY = "history"
    TRASH_COPY = "trash-copy"
    HELD_EDIT = "held-edit"


class Refusal(StrEnum):
    """Why there is no plan for this item."""

    NOT_FOUND = "NOT_FOUND"
    ONLY_IN_TRASH = "ONLY_IN_TRASH"
    NO_REFERENCE = "NO_REFERENCE"
    BELONGS_TO_PAGE = "BELONGS_TO_PAGE"
    PROTECTED = "PROTECTED"
    SHARED_REFERENCE = "SHARED_REFERENCE"
    LINK_UNSURE = "LINK_UNSURE"
    NOTE_NOT_FOUND = "NOTE_NOT_FOUND"
    NOTE_IN_SET = "NOTE_IN_SET"
    HELD_EDIT_OF_ANOTHER = "HELD_EDIT_OF_ANOTHER"
    COMMENTS_UNSURE = "COMMENTS_UNSURE"
    UNREADABLE = "UNREADABLE"
    SAME_LINE_ID = "SAME_LINE_ID"
    NOT_LISTED = "NOT_LISTED"


#: What ends each refusal.
REMEDY: Mapping[Refusal, str] = MappingProxyType({
    Refusal.NOT_FOUND: "Name the item by its reference, as the app shows it.",
    Refusal.ONLY_IN_TRASH: "Restore the item from the Trash, then ask again.",
    Refusal.NO_REFERENCE: "Give the page a reference first, with the repair that the audit of the memory names.",
    Refusal.BELONGS_TO_PAGE: "Name the page that this one belongs to. It is the other place in this refusal.",
    Refusal.PROTECTED: "Only a saved note, Source or file can be removed. Change this page with its own tool.",
    Refusal.SHARED_REFERENCE: "Two pages have one reference, and nobody can tell which one a citation means. No step "
                              "of the product ends this yet.",
    Refusal.LINK_UNSURE: "Make the link on the first page name one page by its full path, then ask again.",
    Refusal.NOTE_NOT_FOUND: "Write the request note first, and name it by its reference.",
    Refusal.NOTE_IN_SET: "Write the request in a page that is not part of the item.",
    Refusal.HELD_EDIT_OF_ANOTHER: "Settle the held edit first. It is an edit of another page at the path of the item.",
    Refusal.COMMENTS_UNSURE: "Let the service finish the page of comments of this link, then stop it and ask again.",
    Refusal.UNREADABLE: "Make the place readable. A damaged database needs a repair first.",
    Refusal.SAME_LINE_ID: "Two lines have the same short id. Start a new case with another case code.",
    Refusal.NOT_LISTED: "The run would take something that the list does not name. Nothing ends this but a fix of the "
                        "program.",
})


class PlanRefused(RuntimeError):
    """The item cannot be planned. `refusals` gives the places for each code. The message names no place."""

    def __init__(self, refusals: Mapping[Refusal, Iterable[Place]]) -> None:
        self.refusals = {code: tuple(dict.fromkeys(places)) for code, places in refusals.items()}
        #: The keys of the owner, once the plan has read them in the request note. The places are for the owner alone.
        self.recipients: tuple[str, ...] = ()
        super().__init__("; ".join(
            f"{code.value} ({len(places)}): {REMEDY[code]}" for code, places in self.refusals.items()
        ))


@dataclass(frozen=True, slots=True)
class Member:
    """One page, file or row of the item."""

    place: Place
    kind: Kind
    #: The digest of its bytes, as the account holds them now.
    sha256: str
    #: The vault path of the page that it belongs to, None for the item itself.
    of: str | None = None


@dataclass(frozen=True, slots=True)
class ItemSet:
    """Everything that belongs to one item, as the account holds it now."""

    #: The item's page, its reference and its title.
    page: str
    reference: str
    title: str
    #: The digest over the live pages and originals of the set. An edit of any of them changes it.
    digest: str
    members: tuple[Member, ...]
    #: The ids of its pages, and the paths that they and their originals had before.
    identities: frozenset[str]
    earlier_paths: frozenset[str]
    #: The new bytes of each page that stays without the words that it copied from the item.
    cleared: Mapping[str, bytes]
    #: Each original, page of comments or copy that stays, because another filing that stays names it too.
    shared: Mapping[str, tuple[str, ...]]
    #: Copies that may belong to the item and that no record proves. The owner answers for each.
    unsure: tuple[Place, ...]
    #: Originals of the item whose bytes are in the media store and not on the volume.
    offloaded: tuple[str, ...]
    #: Pages and records that nobody can read, so nobody can tell whether they belong to the item.
    unread: tuple[Place, ...]

    def paths(self) -> frozenset[str]:
        """The vault path of each page and file of the set."""
        return frozenset(each.place.path for each in self.members if each.place.tree is Tree.VAULT)

    def other_places(self) -> frozenset[Place]:
        """The files and rows of the set outside the vault."""
        return frozenset(each.place for each in self.members if each.place.tree is not Tree.VAULT)


# ------------------------------------------------------------------------------------------------------ reading a cell


class Cell:
    """The pages and files of an account at rest. A page's bytes come from the store where the store holds it."""

    def __init__(self, folders: Folders) -> None:
        self.folders, self.root = folders, folders.vault
        self._conn: sqlite3.Connection | None = None
        store = folders.state / STORE_FILENAME
        try:
            if store.is_file():
                self._conn = sqlite3.connect(cell_remove_carry.at_rest(store), uri=True)
            #: Whether the pages live in the store. A store older than that table holds none (`vault_store.mode`).
            self.paged = self._conn is not None and self._has_table("store_mode") and bool(self._conn.execute(
                "SELECT 1 FROM store_mode WHERE id = 1 AND mode = ?", (mode.STORE_MODE,)).fetchone())
            self._stored: dict[str, int] = {}
            if self.paged and self._conn is not None:
                self._stored = dict(self._conn.execute("SELECT path, size FROM store_pages"))
        except sqlite3.Error as error:
            self.close()
            raise PlanRefused({Refusal.UNREADABLE: [Place(Tree.STATE, STORE_FILENAME)]}) from error
        #: Every file of the vault with its size, and every page that the store holds.
        self.sizes: dict[str, int] = {}
        try:
            for name, entry in cell_remove_carry.walk(self.root, None):
                if entry.is_file(follow_symlinks=False):
                    self.sizes[name] = entry.stat(follow_symlinks=False).st_size
        except OSError as error:
            self.close()
            raise PlanRefused({Refusal.UNREADABLE: [Place(Tree.VAULT, "")]}) from error
        #: The files that the disk has.
        self.on_disk = frozenset(self.sizes)
        self.sizes |= self._stored
        self.ordered = sorted(self.sizes)

    def __enter__(self) -> Cell:
        return self

    def __exit__(self, *_error: object) -> None:
        self.close()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()

    def _has_table(self, name: str) -> bool:
        return self._conn is not None and self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None

    def query(self, table: str, sql: str, *arguments: object) -> list[tuple[Any, ...]]:
        """Rows of the store that hold no text of a page. Empty for a store without this table."""
        return self._conn.execute(sql, arguments).fetchall() if self._conn is not None and self._has_table(table) else []

    def stored(self, path: str) -> bool:
        """Whether the store holds this page. Its file on the disk is a copy then."""
        return path in self._stored

    def body(self, path: str) -> bytes:
        """The bytes of one page or file. Raises `OSError` or `sqlite3.Error` when they cannot be read."""
        if path in self._stored and self._conn is not None:
            return bytes(self._conn.execute("SELECT body FROM store_pages WHERE path = ?", (path,)).fetchone()[0])
        return (self.root / path).read_bytes()

    def sha256(self, path: str) -> str:
        if path in self._stored:
            return hashlib.sha256(self.body(path)).hexdigest()
        return cell_remove_carry.sha256_of(self.root / path)

    def below(self, folder: str) -> Iterator[str]:
        """The files inside `folder`, at any depth."""
        prefix = f"{folder}/"
        for at in range(bisect_left(self.ordered, prefix), len(self.ordered)):
            if not self.ordered[at].startswith(prefix):
                return
            yield self.ordered[at]

    def held_edits(self) -> Iterator[tuple[Place, str, bytes | None]]:
        """Each edit from outside that the store set aside: its row, the path that it was made for, and its bytes."""
        if not self.paged or self._conn is None:
            return
        rows = self._conn.execute("SELECT rowid, path FROM store_held ORDER BY path").fetchall()
        for row, path in rows:
            body, digest = self._conn.execute("SELECT body, sha256 FROM store_held WHERE rowid = ?", (row,)).fetchone()
            if not body and digest is not None and path in self.on_disk:
                # The row of a very large edit has no bytes, and the edit is in the file alone (`vault_store.held`).
                edited = (self.root / path).read_bytes()
                body = edited if hashlib.sha256(edited).hexdigest() == digest else body
            yield Place(Tree.STATE, STORE_FILENAME, "store_held", json.dumps([row], separators=(",", ":"))), path, body


def fields_of(body: bytes) -> dict[str, Any] | None:
    """The frontmatter of a page, empty for a page without one, and None for a page that cannot be read."""
    from .vault import parse_frontmatter

    try:
        return parse_frontmatter(body.decode("utf-8"), reject_invalid_values=True)[0]
    except ValueError:
        return None


# ------------------------------------------------------------------------------------------------------------ the index


@dataclass(frozen=True, slots=True)
class PageFacts:
    """What a removal needs to know of a page."""

    path: str
    identity: str | None
    kind: str
    #: Each pointer link with its `erase` value.
    links: tuple[tuple[str, str], ...]
    earlier: tuple[str, ...]
    original: str | None
    binding: originals.BinaryBinding | None
    address: str | None
    #: The page that replaced this earlier extraction, and the earlier extractions that this page lists.
    successors: tuple[str, ...]
    predecessors: tuple[str, ...]
    offloaded: bool

    @property
    def trashed(self) -> bool:
        return trash_metadata.is_inside_trash(self.path)


class _Names:
    """Pages by a path that a link can give them, and by the file name alone, which a short link writes."""

    def __init__(self) -> None:
        self.full: dict[str, list[str]] = {}
        self.short: dict[str, list[str]] = {}

    def add(self, name: str, page: str) -> None:
        key = link_key(name)
        self.full.setdefault(key, []).append(page)
        self.short.setdefault(key.rpartition("/")[2], []).append(page)

    def find(self, key: str) -> list[str]:
        return self.full.get(key) or ([] if "/" in key else self.short.get(key, []))


def link_key(path: str) -> str:
    """What a link and a path compare by: below the managed folder, without the page ending."""
    return managed_relative(plain(path)).removesuffix(".md")


def plain(path: str) -> str:
    return unicode_forms.normalize("NFC", path.replace("\\", "/").strip().lstrip("/"))


def _deletion(path: str) -> tuple[str, ...]:
    """What one deletion put in the Trash: the folder of the day and the entry in it."""
    return PurePosixPath(managed_relative(path)).parts[:3]


def _links(fields: Mapping[str, Any], name: str) -> tuple[str, ...]:
    return tuple(page_fields.carried_keys(fields.get(name)))


class Index:
    """One look at every page of the account, and what the pages say about each other."""

    def __init__(self, cell: Cell) -> None:
        self.cell = cell
        self.pages: dict[str, PageFacts] = {}
        self.by_id: dict[str, list[str]] = {}
        #: The pages by the path of the original that they file.
        self.filed: dict[str, list[str]] = {}
        #: The pages by the digest of their original, which is all that a shared store of originals knows.
        self.by_digest: dict[str, list[str]] = {}
        self.unread: list[Place] = []
        self._now, self._before, self._originals = _Names(), _Names(), _Names()
        self._deleted: _Names | None = None
        self._census = trash_metadata.PlacementCensus(cell.root)
        self._origins: dict[str, str | None] = {}
        relayouts = self._relayouts()
        for path in cell.ordered:
            if not originals.is_note_path(path):
                continue
            try:
                body = cell.body(path)
            except OSError:
                body = b"\xff"
            fields = fields_of(body)
            if fields is None:
                self.unread.append(Place(Tree.VAULT, path))
                fields = {}
            identity = memory_refs.read_identity(fields).id
            links = []
            for pointer in page_fields.ERASED_POINTERS:
                value = fields.get(pointer.field)
                if pointer.link_key is not None:
                    value = value.get(pointer.link_key) if isinstance(value, Mapping) else None
                links += [(pointer.erase, link) for link in page_fields.carried_keys(value)]
            self._add(PageFacts(
                path, identity, str(fields.get("type") or "").casefold(), tuple(links),
                tuple(page_lineage.iter_claims(path, fields, identity, relayouts)), originals.note_original(fields),
                originals.binary_binding(fields), fields["url"] if isinstance(fields.get("url"), str) else None,
                _links(fields, _SUPERSEDED_BY), _links(fields, _PRIOR_EXTRACTIONS), _offloaded(fields),
            ))
        #: For each `erase` value, the pages that a page points to, and for a page the pages that point to it.
        self.pointed: dict[str, dict[str, set[str]]] = {value: {} for value in page_fields.ERASES}
        self.pointing: dict[str, dict[str, set[str]]] = {value: {} for value in page_fields.ERASES}
        for page in self.pages.values():
            for erase, link in page.links:
                for other in self.named_by(page, link):
                    if other != page.path:
                        self.pointed[erase].setdefault(page.path, set()).add(other)
                        self.pointing[erase].setdefault(other, set()).add(page.path)

    def _relayouts(self) -> relayout_record.Relayouts | None:
        path = relayout_record.record_rel(self.cell.root)
        if path not in self.cell.sizes:
            return None
        try:
            return relayout_record.load(self.cell.root, self.cell.body)
        except (OSError, ValueError, RuntimeError):
            self.unread.append(Place(Tree.VAULT, path))
            return None

    def _add(self, page: PageFacts) -> None:
        self.pages[page.path] = page
        self._now.add(page.path, page.path)
        if page.identity is not None:
            self.by_id.setdefault(page.identity, []).append(page.path)
        for earlier in page.earlier:
            self._before.add(earlier, page.path)
        if page.original is not None:
            self.filed.setdefault(plain(page.original), []).append(page.path)
            self._originals.add(page.original, page.path)
        if page.binding is not None:
            self.by_digest.setdefault(page.binding.sha256, []).append(page.path)

    def origin(self, path: str) -> str | None:
        """Where a file of the Trash was before its deletion, None when no record tells it."""
        if path not in self._origins:
            origin, failed = trash_metadata.trashed_from(self._census, path)
            if failed:
                self.unread.append(Place(Tree.VAULT, path + _TRASH_RECORD))
            self._origins[path] = None if origin is None else plain(origin)
        return self._origins[path]

    def named_by(self, page: PageFacts, link: str) -> list[str]:
        """Every page that `link` on `page` can name. More than one means that the link does not say which.

        On a live page that is the page which is there now, because a move rewrites the links to it, then one that moved
        away, then one in the Trash. On a page in the Trash nobody rewrites a link, so a page of the same deletion comes
        first, and else every page that is or was there counts. The path of an original stands for the pages that file it.
        """
        target = link.strip()
        if target.startswith("[[") and target.endswith("]]"):
            target = target[2:-2].split("|", 1)[0].split("#", 1)[0]
        elif target.startswith("../"):
            target = posixpath.normpath(posixpath.join(posixpath.dirname(page.path), target))
        key = link_key(target)
        here = self.filed.get(plain(target)) or self._now.find(key)
        if not page.trashed:
            live = [path for path in here if not self.pages[path].trashed]
            return live or self._before.find(key) or here or self._in_trash(key)
        all_that_were = list(dict.fromkeys((*here, *self._before.find(key), *self._in_trash(key))))
        together = [path for path in all_that_were if _deletion(path) == _deletion(page.path)]
        return together or all_that_were

    def _in_trash(self, key: str) -> list[str]:
        """The deleted pages that had this name."""
        if self._deleted is None:
            self._deleted = _Names()
            for path, page in self.pages.items():
                if page.trashed and (origin := self.origin(path)) is not None:
                    self._deleted.add(origin, path)
        return self._deleted.find(key)

    def claimants(self, key: str) -> list[str]:
        """Every page that is or was at the place that `key` names, and every page that files an original there."""
        return list(dict.fromkeys((
            *self._now.find(key), *self._before.find(key), *self._in_trash(key), *self._originals.find(key),
        )))


def _offloaded(fields: Mapping[str, Any]) -> bool:
    """Whether the page names a copy of its original in the media store."""
    return any(
        originals.stored_reference(value) is not None or originals.replica_references(value) for value in fields.values()
        if isinstance(value, Mapping | list)
    )


# ------------------------------------------------------------------------------------------------------------- the set


def resolve(folders: Folders, item: str, *, note: str | None = None, given_up: frozenset[str] = frozenset()) -> ItemSet:
    """The set of the item that `item` names: a reference, an id or the vault path of its page.

    `note` names the request note, which must not belong to the set. `given_up` holds the vault paths of copies that are
    no part of the item and that the owner answered with "it goes": such a copy no longer keeps an original that it
    shares with the item. Raises `PlanRefused`.
    """
    with opened(folders) as index:
        return set_of(index, item, note=note, given_up=given_up)


@contextmanager
def opened(folders: Folders) -> Iterator[Index]:
    """One look at an account at rest, with the paths named by its own layout while it is open."""
    cell_remove_carry.check_store(folders.state)
    with cell_remove_carry.layout_of(folders.vault), Cell(folders) as cell, _named_errors(cell):
        yield Index(cell)


def set_of(index: Index, item: str, *, note: str | None = None, given_up: frozenset[str] = frozenset()) -> ItemSet:
    """`resolve` for an account that is open already."""
    with _named_errors(index.cell):
        return _Resolver(index.cell, index, given_up).read(item, note)


@contextmanager
def _named_errors(cell: Cell) -> Iterator[None]:
    """Turn a read that fails into a refusal that gives the place and holds no text."""
    try:
        yield
    except (OSError, sqlite3.Error) as error:
        raise PlanRefused({Refusal.UNREADABLE: [Place(Tree.VAULT, _name_of(cell, error))]}) from error


def _name_of(cell: Cell, error: BaseException) -> str:
    filename = getattr(error, "filename", None)
    try:
        return Path(str(filename)).relative_to(cell.root).as_posix() if filename else ""
    except ValueError:
        return ""


def refused_type(cell: Cell, page: PageFacts) -> bool:
    """Whether this page is one that a removal never takes: the service's own, a collection, an Entity, a list."""
    below = managed_split(page.path)
    if below is None:
        return True
    if below.startswith(f"{trash_metadata.TRASH_SUBPATH}/"):
        # A deleted page keeps its type. Its folder in the Trash says nothing of it.
        folders: tuple[str, ...] = ()
    else:
        folders = PurePosixPath(below).parts[:-1]
        of_store = ownership.classify(page.path) is ownership.Ownership.PAGE
        if not of_store and _part_owner(page.path) is None:
            return True
    registered = note_types.shipped_registry().types.get(page.kind)
    return (
        any(part.startswith("_") for part in folders)
        or reserved_paths.classify_logical(page.path).descriptor_id is not None
        or indexes.generated_listing_kind(cell.root, page.path) is not None
        or registered is not None and (note_types.entity(registered) or note_types.collection_manifest(registered))
    )


# The import of `extraction_parts` loads the media code, so each function that needs it imports it.


def _part_owner(path: str) -> str | None:
    from . import extraction_parts

    owner = extraction_parts.source_page_for(Path(path))
    return None if owner is None else owner.as_posix()


def _parts_of(cell: Cell, path: str) -> Iterator[str]:
    from . import extraction_parts

    for part in cell.below(extraction_parts.folder_for(Path(path)).as_posix()):
        if originals.is_note_path(part) and extraction_parts.part_number(Path(part)) is not None:
            yield part


@dataclass(slots=True)
class _Resolver:
    cell: Cell
    index: Index
    given_up: frozenset[str]
    refusals: dict[Refusal, list[Place]] = field(default_factory=dict)
    #: The set while it grows: the vault path, why it is in it and the page that it belongs to.
    kinds: dict[str, tuple[Kind, str | None]] = field(default_factory=dict)
    unsure: dict[Place, None] = field(default_factory=dict)
    shared: dict[str, tuple[str, ...]] = field(default_factory=dict)
    _receipts: list[dict[str, Any]] | None = None

    def refuse(self, code: Refusal, *paths: str) -> None:
        self.refusals.setdefault(code, []).extend(Place(Tree.VAULT, path) for path in paths)

    def read(self, item: str, note: str | None) -> ItemSet:
        target = self._target(item)
        self._close(target.path)
        cleared, parts = self._copied_text()
        pages = [path for path in self.kinds if path in self.index.pages]
        for path in parts:
            self.kinds.setdefault(path, (Kind.COPIED_TEXT, _part_owner(path)))
        self._files()
        held = self._held()
        self._check(pages, note)
        if self.refusals:
            raise PlanRefused(self.refusals)
        members = [Member(Place(Tree.VAULT, path), kind, self.cell.sha256(path), of)
                   for path, (kind, of) in sorted(self.kinds.items())] + held
        ids = frozenset(identity for path in self.kinds if (page := self.index.pages.get(path)) is not None
                        and self.kinds[path][0] is not Kind.ORIGINAL and (identity := page.identity) is not None)
        fields = fields_of(self.cell.body(target.path)) or {}
        return ItemSet(
            page=target.path,
            reference=memory_refs.memory_ref(str(target.identity)),
            title=str(fields.get("title") or PurePosixPath(target.path).stem),
            digest=self._digest(members),
            members=tuple(members),
            identities=ids,
            earlier_paths=self._earlier() - self.kinds.keys(),
            cleared=MappingProxyType(cleared),
            shared=MappingProxyType(dict(sorted(self.shared.items()))),
            unsure=tuple(place for place in sorted(self.unsure) if place.path not in self.kinds),
            offloaded=tuple(sorted(
                str(page.original) for path in pages if (page := self.index.pages[path]).offloaded
                and page.original is not None and self._as_named(page.original) not in self.cell.on_disk
                and self._pooled(page) is None
            )),
            unread=tuple(dict.fromkeys(self.index.unread)),
        )

    # ------------------------------------------------------------------------------------------------- the named page

    def _named(self, name: str) -> list[str]:
        """The pages that a reference, an id or a vault path names."""
        identity = memory_refs.parse_memory_ref(name) or memory_refs.normalize_id(name)
        named = [name] if identity is None else self.index.by_id.get(identity, [])
        return [path for path in named if path in self.index.pages]

    def _target(self, item: str) -> PageFacts:
        pages, named = self.index.pages, self._named(item)
        live = [path for path in named if not pages[path].trashed]
        if not named:
            raise PlanRefused({Refusal.NOT_FOUND: self.index.unread})
        if not live:
            raise PlanRefused({Refusal.ONLY_IN_TRASH: [Place(Tree.VAULT, path) for path in named]})
        if len(live) > 1:
            raise PlanRefused({Refusal.SHARED_REFERENCE: [Place(Tree.VAULT, path) for path in live]})
        page = pages[live[0]]
        owners = [] if (owner := _part_owner(page.path)) is None else [owner]
        owners += sorted(self.index.pointed[page_fields.ERASE_WITH_PARENT].get(page.path, ()))
        owners += sorted(owner for owner, earlier in self._earlier_extractions() if earlier == page.path)
        if owners:
            self.refuse(Refusal.BELONGS_TO_PAGE, page.path, *owners)
        if refused_type(self.cell, page):
            self.refuse(Refusal.PROTECTED, page.path)
        if page.identity is None:
            self.refuse(Refusal.NO_REFERENCE, page.path)
        if self.refusals:
            raise PlanRefused(self.refusals)
        return page

    def _earlier_extractions(self) -> Iterator[tuple[str, str]]:
        """Each page with an earlier extraction that it lists and that names it back. One side alone proves nothing."""
        for page in self.index.pages.values():
            for link in page.predecessors:
                for earlier in self.index.named_by(page, link):
                    other = self.index.pages[earlier]
                    if any(page.path in self.index.named_by(other, back) for back in other.successors):
                        yield page.path, earlier

    # ------------------------------------------------------------------------------------------------------ the pages

    def _close(self, start: str) -> None:
        """Every page that goes with the named one."""
        earlier: dict[str, list[str]] = {}
        for owner, page in self._earlier_extractions():
            earlier.setdefault(owner, []).append(page)
        waiting: list[tuple[str, Kind, str | None]] = [(start, Kind.ITEM, None)]
        while waiting:
            while waiting:
                path, kind, of = waiting.pop()
                if path in self.kinds:
                    continue
                self.kinds[path] = (Kind.TRASH_COPY if trash_metadata.is_inside_trash(path) else kind), of
                waiting += [(part, Kind.PART, path) for part in _parts_of(self.cell, path)]
                waiting += [(page, Kind.PART, path) for page in earlier.get(path, ())]
                waiting += [(copy, Kind.TRASH_COPY, path) for copy in self._proven_copies(path)]
            waiting += self._children()
            waiting += self._comments()

    def _claimed(self, paths: Iterable[str]) -> tuple[list[str], list[str]]:
        """These pages, apart into those of the set and the others."""
        ordered = sorted(paths)
        return [path for path in ordered if path in self.kinds], [path for path in ordered if path not in self.kinds]

    def _children(self) -> Iterator[tuple[str, Kind, str | None]]:
        """The pages that name a page of the set as their parent, and no page outside it."""
        for child, parents in self.index.pointed[page_fields.ERASE_WITH_PARENT].items():
            ours, others = self._claimed(parents)
            if ours and not others and child not in self.kinds:
                yield child, Kind.PART, ours[0]

    def _comments(self) -> Iterator[tuple[str, Kind, str | None]]:
        """The pages of comments that no page outside the set names."""
        owners = self.index.pointing[page_fields.ERASE_WITH_LAST_OWNER]
        for page, comments in self.index.pointed[page_fields.ERASE_WITH_LAST_OWNER].items():
            if page not in self.kinds or self._differ(comments):
                continue
            for comment in sorted(comments):
                if comment not in self.kinds and not self._claimed(owners[comment])[1]:
                    yield comment, Kind.COMMENTS, page
        yield from self._comments_of_a_job()

    def _differ(self, paths: Iterable[str]) -> bool:
        """Whether these are different pages, and not one page with its deleted copies."""
        return len({self.index.pages[path].identity or path for path in paths}) > 1

    def _comments_of_a_job(self) -> Iterator[tuple[str, Kind, str | None]]:
        """The page of comments that a job filed for a link of the set and that no page names yet."""
        from . import duplicates, link_acquisition

        folder = self.cell.folders.state / link_acquisition.RECORDS
        addresses = {duplicates.canonical_url(page.address): page.path for page in self.index.pages.values()
                     if page.address is not None and page.path in self.kinds}
        addresses.pop(None, None)
        if not addresses or not folder.is_dir():
            return
        kept = {duplicates.canonical_url(page.address) for page in self.index.pages.values()
                if page.address is not None and page.path not in self.kinds and not page.trashed}
        owners = self.index.pointing[page_fields.ERASE_WITH_LAST_OWNER]
        for file in sorted(folder.glob("*.json")):
            place = Place(Tree.STATE, f"{link_acquisition.RECORDS}/{file.name}")
            record = self._json(file, place)
            if not isinstance(record, dict) or record.get("kind") != link_acquisition.COMMENTS:
                continue
            request = record.get("request")
            address = request.get("canonical") if isinstance(request, dict) else None
            # Another Source of the same address keeps the page, so its job may still link it there.
            if address not in addresses or address in kept:
                continue
            page = record.get("page")
            if page in self.index.pages:
                if page not in self.kinds and not self._claimed(owners.get(page, ()))[1]:
                    yield page, Kind.COMMENTS, addresses[address]
            elif page is None and record.get("page_asked"):
                # The job asked for the page and never heard back, so only the bytes could tell which page it is.
                self.refusals.setdefault(Refusal.COMMENTS_UNSURE, []).append(place)

    def _json(self, file: Path, place: Place) -> Any:
        try:
            return json.loads(file.read_bytes())
        except (OSError, ValueError):
            if place not in self.index.unread:
                self.index.unread.append(place)
            return None

    # -------------------------------------------------------------------------------------------- copies in the Trash

    def _proven_copies(self, path: str) -> Iterator[str]:
        """The deleted copies of one page of the set."""
        page = self.index.pages.get(path)
        if page is None:
            return
        for other in self.index.by_id.get(page.identity, ()) if page.identity is not None else ():
            if other != path and self.index.pages[other].trashed and self._is_copy(self.index.pages[other], page):
                yield other
        if page.binding is not None:
            for copy in self.index.filed.get(plain(page.binding.path), ()):
                other = self.index.pages[copy]
                # A copy with a reference of its own is another filing of the same file.
                if (other.trashed and other.identity is None and other.binding == page.binding
                        and self.index.origin(copy) is not None and self._tied(other) is not False
                        and not any(self._outsider(each) and not self.index.pages[each].trashed
                                    for each in self.index.filed[plain(page.binding.path)])):
                    yield copy

    def _outsider(self, path: str) -> bool:
        return path not in self.kinds and path not in self.given_up

    def _is_copy(self, copy: PageFacts, page: PageFacts) -> bool:
        tied = self._tied(copy)
        if tied is not None:
            return tied
        return self.index.origin(copy.path) in {plain(path) for path in (page.path, *page.earlier)}

    def _tied(self, copy: PageFacts) -> bool | None:
        """Whether an import receipt ties this copy to the set or to another filing. None when no receipt names it."""
        origin, binding = self.index.origin(copy.path), copy.binding
        tied = {
            memory_refs.parse_memory_ref(receipt.get("ref")) for receipt in self._import_receipts()
            if origin is not None and plain(str(receipt.get("page"))) == origin
            or binding is not None and receipt.get("original_sha256") == binding.sha256
            and plain(str(receipt.get("artifact"))) == plain(binding.path)
        } - {None}
        if not tied:
            return None
        ours = {page.identity for path in self.kinds if (page := self.index.pages.get(path)) is not None}
        return bool(tied & ours)

    def _import_receipts(self) -> list[dict[str, Any]]:
        from . import source_imports

        if self._receipts is None:
            self._receipts = []
            folder = source_imports.receipt_root(self.cell.root).relative_to(self.cell.root).as_posix()
            for path in self.cell.below(folder):
                place = Place(Tree.VAULT, path)
                receipt = self._json(self.cell.root / path, place) if path in self.cell.on_disk else None
                if isinstance(receipt, dict):
                    self._receipts.append(receipt)
        return self._receipts

    # ------------------------------------------------------------------------------------------------------ the files

    def _files(self) -> None:
        """The originals, the relation files, the kept history and the Trash records of the pages of the set."""
        pages = [self.index.pages[path] for path in self.kinds if path in self.index.pages]
        found: dict[str, tuple[Kind, str | None]] = {}
        bound: dict[int, dict[str, str]] = {}
        known: dict[str, str] = {}
        for page in pages:
            if page.original is None:
                continue
            original = self._as_named(page.original)
            if page.binding is not None:
                bound.setdefault(page.binding.size, {})[page.binding.sha256] = page.path
                known.update(dict.fromkeys((original, *page.earlier), page.path))
                pooled = self._pooled(page)
                others = [path for path in self.index.by_digest[page.binding.sha256] if self._outsider(path)]
                if pooled is not None and others:
                    self.shared[pooled] = tuple(others)
                elif pooled is not None:
                    found[pooled] = (Kind.ORIGINAL, page.path)
            if original not in self.cell.sizes:
                continue
            if page.trashed and (page.binding is None or self.cell.sha256(original) != page.binding.sha256):
                # A deleted page still names the old path of its original, where another file can be now.
                continue
            others = [path for path in self.index.filed.get(plain(page.original), ()) if self._outsider(path)]
            if others:
                self.shared[original] = tuple(others)
            else:
                found.setdefault(original, (Kind.ORIGINAL, page.path))
        found |= self._deleted_originals(pages, bound, known)
        for page in pages:
            relations = page.path + reserved_paths.RELATIONS_FILE_SUFFIX
            if relations in self.cell.sizes:
                found[relations] = (Kind.COMPANION, page.path)
            reference = memory_refs.memory_ref(page.identity) if page.identity else context_refs.vault_ref(page.path)
            for entry in self.cell.below(compiled_history.history_dir(reference)):
                found[entry] = (Kind.HISTORY, page.path)
        for path, why in found.items():
            self.kinds.setdefault(path, why)
        for path in [path for path in self.kinds if trash_metadata.is_inside_trash(path)]:
            # The page of a deleted original lies beside it, and only the original has a record.
            for root in (path, path.removesuffix(".md")):
                if root + _TRASH_RECORD in self.cell.sizes and (root in self.kinds or root not in self.cell.sizes):
                    self.kinds.setdefault(root + _TRASH_RECORD, (Kind.TRASH_COPY, path))

    def _pooled(self, page: PageFacts) -> str | None:
        """The file of the page's original in the shared store of originals, where it has one."""
        from . import original_pool

        if page.binding is None:
            return None
        path = original_pool.object_path(self.cell.root, page.binding.sha256).relative_to(self.cell.root).as_posix()
        return path if path in self.cell.on_disk else None

    def _as_named(self, path: str) -> str:
        """The spelling that the disk has of a path that a page names."""
        if path in self.cell.sizes:
            return path
        wanted = plain(path)
        return next((name for name in self.cell.below(posixpath.dirname(path)) if plain(name) == wanted), path)

    def _deleted_originals(
        self, pages: list[PageFacts], bound: Mapping[int, Mapping[str, str]], known: Mapping[str, str],
    ) -> dict[str, tuple[Kind, str | None]]:
        """The originals in the Trash that a record ties to the set: by the page of the same deletion, or by path and
        digest. The same digest alone ties nothing."""
        found: dict[str, tuple[Kind, str | None]] = {}
        together: dict[tuple[str, ...], list[PageFacts]] = {}
        for page in pages:
            if page.trashed and page.original is not None:
                together.setdefault(_deletion(page.path), []).append(page)
        names = {plain(path): page for path, page in known.items()}
        for path, size in self.cell.sizes.items():
            page = self.index.pages.get(path)
            if (not trash_metadata.is_inside_trash(path) or path in self.kinds or path.endswith(_TRASH_RECORD)
                    or _deletion(path) not in together and size not in bound
                    # A captured Markdown file has no reference of its own. Any other page has its own proof.
                    or page is not None and page.identity is not None):
                continue
            origin = self.index.origin(path)
            if origin is None:
                continue
            beside = [page.path for page in together.get(_deletion(path), ()) if plain(str(page.original)) == origin]
            owner = beside[0] if beside else (
                names.get(origin) if size in bound and self.cell.sha256(path) in bound[size] else None
            )
            if owner is None:
                continue
            others = [other for other in self.index.filed.get(origin, ())
                      if self._outsider(other) and _deletion(other) == _deletion(path)]
            if others:
                self.shared[path] = tuple(others)
            else:
                found[path] = (Kind.TRASH_COPY, owner)
        return found

    def _copied_text(self) -> tuple[dict[str, bytes], list[str]]:
        """Each page that holds text of the set through its own link, without that text, and the further parts of it."""
        cleared, parts = {}, []
        for page, sources in self.index.pointed[page_fields.ERASE_COPIED_TEXT].items():
            ours, others = self._claimed(sources)
            if not ours or others or page in self.kinds:
                continue
            cleared[page] = without_copied_text(self.cell.body(page))
            parts += _parts_of(self.cell, page)
        return cleared, parts

    # ----------------------------------------------------------------------------------------------------- held edits

    def _held(self) -> list[Member]:
        """The edits from outside that were made for a page of the set, in the store and as saved files."""
        ids = {page.identity for path in self.kinds if (page := self.index.pages.get(path)) is not None} - {None}
        now = {plain(path) for path in self.kinds}
        before = {plain(path) for path in self._earlier()}
        found = []
        for place, path, body in self.cell.held_edits():
            identity = self._identity_in(path, body)
            if plain(path) in now:
                if identity is not None and identity not in ids:
                    self.refusals.setdefault(Refusal.HELD_EDIT_OF_ANOTHER, []).append(place)
                found.append(Member(place, Kind.HELD_EDIT, hashlib.sha256(body or b"").hexdigest(), path))
            elif plain(path) in before and identity in ids:
                found.append(Member(place, Kind.HELD_EDIT, hashlib.sha256(body or b"").hexdigest(), path))
        for place, file, paths in held_exports(self.cell.folders):
            if not any(path in now or path in before for path in paths):
                continue
            body = file.read_bytes()
            identity = self._identity_in(paths[0], body)
            if identity is None:
                self.unsure[place] = None
            elif identity in ids:
                found.append(Member(place, Kind.HELD_EDIT, hashlib.sha256(body).hexdigest(), paths[-1]))
        return found

    @staticmethod
    def _identity_in(path: str, body: bytes | None) -> str | None:
        fields = fields_of(body) if body is not None and originals.is_note_path(path) else None
        return memory_refs.read_identity(fields).id if fields else None

    # --------------------------------------------------------------------------------------------------------- checks

    def _earlier(self) -> set[str]:
        """The paths that the pages of the set had, and where its deleted copies were."""
        earlier: set[str] = set()
        for path in self.kinds:
            page = self.index.pages.get(path)
            if page is not None:
                earlier.update(page.earlier)
                if page.trashed and (origin := self.index.origin(path)) is not None:
                    earlier.add(origin)
        return earlier

    def _check(self, pages: list[str], note: str | None) -> None:
        """Every reason that only the whole set can show."""
        files = {path for path, (kind, _of) in self.kinds.items() if kind is Kind.ORIGINAL}
        pairs: dict[str, None] = {}
        for path in pages:
            page = self.index.pages[path]
            if path in files:
                continue
            if refused_type(self.cell, page):
                self.refuse(Refusal.PROTECTED, path)
            others = [other for other in self.index.by_id.get(page.identity, ()) if other not in self.kinds] \
                if page.identity is not None else []
            if others:
                pairs.update(dict.fromkeys((path, *others)))
        if pairs:
            self.refuse(Refusal.SHARED_REFERENCE, *pairs)
        self._check_links()
        if note is not None:
            live = [path for path in self._named(note) if not self.index.pages[path].trashed]
            if not live:
                self.refuse(Refusal.NOTE_NOT_FOUND)
            if any(path in self.kinds for path in live):
                self.refuse(Refusal.NOTE_IN_SET, *live)

    def _digest(self, members: Iterable[Member]) -> str:
        """The item's own digest: its live pages and their originals, each by its path and bytes. An original that
        another filing shares counts too, so an answer about that filing changes nothing here."""
        live = {(each.place.path, each.sha256) for each in members if not trash_metadata.is_inside_trash(each.place.path)
                and each.kind not in (Kind.COMPANION, Kind.HISTORY, Kind.HELD_EDIT)}
        live |= {(path, self.cell.sha256(path)) for path in self.shared
                 if path not in self.index.pages and not trash_metadata.is_inside_trash(path)}
        return hashlib.sha256(json.dumps(sorted(live)).encode()).hexdigest()

    def _check_links(self) -> None:
        """A link that names a page of the set and another page too. A live page can be edited. A deleted one cannot, so
        the owner answers for it."""
        owners = self.index.pointing[page_fields.ERASE_WITH_LAST_OWNER]
        for erase in (page_fields.ERASE_WITH_PARENT, page_fields.ERASE_COPIED_TEXT):
            for page, named in self.index.pointed[erase].items():
                ours, others = self._claimed(named)
                if ours and others and page not in self.kinds:
                    if self.index.pages[page].trashed:
                        self.unsure[Place(Tree.VAULT, page)] = None
                    else:
                        self.refuse(Refusal.LINK_UNSURE, page, *ours, *others)
        for page, named in self.index.pointed[page_fields.ERASE_WITH_LAST_OWNER].items():
            if page not in self.kinds:
                continue
            kept = self._claimed(named)[1]
            if self._differ(named) and not self.index.pages[page].trashed:
                self.refuse(Refusal.LINK_UNSURE, page, *sorted(named))
            for comment in kept:
                if others := self._claimed(owners[comment])[1]:
                    self.shared[comment] = tuple(others)
                else:
                    self.unsure[Place(Tree.VAULT, comment)] = None


def held_exports(folders: Folders) -> Iterator[tuple[Place, Path, tuple[str, ...]]]:
    """Each saved outside edit, with the vault paths that it can have been made for: a second save of a day has a number
    in its name."""
    from .vault_store import held

    root = folders.state / held.EXPORT_FOLDER
    if not root.is_dir():
        return
    for name, entry in cell_remove_carry.walk(root, None):
        _day, _, path = name.partition("/")
        if entry.is_file(follow_symlinks=False) and path:
            yield (Place(Tree.STATE, f"{held.EXPORT_FOLDER}/{name}"), Path(entry.path),
                   tuple(dict.fromkeys((plain(path), _EXPORT_NUMBER.sub("", plain(path))))))


def without_copied_text(body: bytes) -> bytes:
    """A page that took its text from a removed one, without that text. A page with an original has its own made again."""
    from . import preserve, prior_extraction, transcript_links
    from .vault import parse_frontmatter

    before = body.decode("utf-8")
    has_original = originals.note_original(parse_frontmatter(before)[0]) is not None
    return transcript_links.without_text_from(preserve.render_kept_extraction(
        before, field_lines=_TEXT_PENDING if has_original else (), text="", parts=None,
        prior_extractions=prior_extraction.links_of(before),
    )).encode("utf-8")
