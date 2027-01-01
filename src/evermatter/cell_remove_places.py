"""Every place outside an item that holds its words or its name (OpenSpec remove-item-from-cloud-cell, task 3).

`find` reads an account at rest and changes nothing. It gives the set of the item, each place that holds a searched
phrase as a line with an id, each place that only names the item, each page that cites it, and each place that nobody
can read. `cell_remove_goes` makes from that, and from the answers of the owner, what a carry takes.

The search looks at every file of the vault and of the folders beside it, except what the new cell builds again. The
text of a page is read from the store where the store holds it. JSON is searched by its decoded strings, and a database
by its rows, so a word that a program wrote with an escape is found too. A file that is neither text, JSON nor a
database is named in `unread`, unless it is an original whose page holds its text. Nothing is passed over in silence.

Text of the account is only in the values that `find` returns, and never in an error or a log line.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from . import (
    cell_remove_carry,
    cell_remove_listing,
    compiled_history,
    context_refs,
    curation,
    markdown_relations,
    media_types,
    memory_refs,
    originals,
    page_lineage,
    registry_history,
    relayout_record,
    reserved_paths,
    save_audit,
    save_settle,
    source_corrections,
    state_families,
    trash_metadata,
    unicode_forms,
    vault,
    voice_profiles,
    write_intake,
    write_intake_pins,
)
from .cell_remove_carry import Code, Folders, Names, Place, Removal
from .cell_remove_listing import Entry, Owner
from .cell_remove_phrases import Found, Phrases, decoded, holds_words, strings, words
from .cell_remove_set import (
    Index,
    ItemSet,
    Kind,
    PageFacts,
    PlanRefused,
    Refusal,
    fields_of,
    held_exports,
    link_key,
    opened,
    plain,
    set_of,
)
from .cli_ops import OpError
from .collection_store import derived_rows
from .collection_store.connection import STORE_FILENAME
from .state_families import Fate, Tree
from .vault_store import ownership, store_guard

#: How many characters of a line id the owner reads and writes.
SHORT_ID = 10
_STORE = Place(Tree.STATE, STORE_FILENAME)
#: The key of what the store keeps of one save of the save core.
_CORE_SAVE = re.compile(f"(?:{re.escape(save_settle.OUTCOME)}|{re.escape(save_settle.RESULT)})([0-9a-f]+)")
_INTAKE = Place(Tree.STATE, ".write-intake.sqlite")
#: A plain text that is larger is read in pieces. Two pieces share enough text to hold any phrase whole.
_WHOLE, _PIECE, _SHARED = 32 * 1024 * 1024, 8 * 1024 * 1024, 64 * 1024
_EMBEDDED_FILE = re.compile(r"!\[[^\]\n]*\]\(<?([^)>\n]+?)>?\)")
#: The folder of an earlier restore beside the vault (`cloud_import_job`, `infra/scripts/cloud_restore.sh`).
_EARLIER_RESTORES = ".restore-prior-*"


class PlaceKind(StrEnum):
    """What holds the words. Places of one kind can share a line."""

    PAGE = "page"
    FILE = "file"
    HISTORY = "history"
    TRASH_COPY = "trash-copy"
    HELD_EDIT = "held-edit"
    KEPT_SAVE = "kept-save"
    UNDO_BUNDLE = "undo-bundle"
    LISTING_ENTRY = "listing-entry"
    RECORD_VERSION = "record-version"
    OTHER_STATE = "other-state"


class Why(StrEnum):
    """Why the owner is asked about a place."""

    PHRASE = "phrase"
    #: A file with the same bytes as an original of the item, and no record that it belongs to the item.
    SAME_FILE = "same-file"
    #: It may belong to the item, and no record proves or disproves it.
    UNSURE = "unsure"


class CitationForm(StrEnum):
    """How a page cites the item. An edit of the page ends each of them."""

    FIELD = "field"
    EMBED = "embed"
    ANCHOR = "anchor"
    RELATION = "relation"


@dataclass(frozen=True, slots=True)
class Occurrence:
    """One place that holds words of the item, or that may belong to it."""

    #: The id of this single place. It changes with the place, its content and the item.
    id: str
    kind: PlaceKind
    why: Why
    #: Where it is. Equal entries of listing pages are one place, and so are the kept versions of the request note that
    #: hold the same lines.
    places: tuple[Place, ...]
    title: str
    #: The words that match, None for a place that is only unsure or has the same bytes.
    found: Found | None
    #: The oldest day on which a record of the product has the words there.
    known_by: str | None
    #: The files and rows that the answer "it goes" takes.
    goes: tuple[Place, ...] = ()
    #: The entries that the same answer cuts out of a listing page.
    entries: tuple[Entry, ...] = ()
    #: The page whose file gets the stored text back with the same answer, because the held edit is in the file too.
    restores: str | None = None
    #: The page whose earlier text a history entry keeps.
    page: str | None = None

    @property
    def can_go(self) -> bool:
        return bool(self.goes or self.entries or self.restores)


@dataclass(frozen=True, slots=True)
class Line:
    """What the owner answers with one id: a single place, or places whose words another one of them holds too."""

    id: str
    kind: PlaceKind
    #: The place with the most phrases, or the page whose history entries follow, then the others.
    members: tuple[Occurrence, ...]

    @property
    def shown(self) -> Occurrence:
        return self.members[0]


@dataclass(frozen=True, slots=True)
class Mention:
    """A place that stays and that only names the item. `names` are the words that stay readable there."""

    place: Place
    names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Citation:
    """A live page that cites the item, which stops the removal until the page is edited."""

    page: str
    form: CitationForm
    #: The field, the kind of the relation, or the number of the line.
    where: str


@dataclass(frozen=True, slots=True)
class ImportedCollection:
    """A collection that imported the item, so its rows hold the item's content."""

    id: str
    collection_id: str
    #: The vault path of its page.
    page: str
    #: Whether it can become empty. The rows of an ordinary collection are a history that loses nothing.
    can_empty: bool
    #: How many imports filled it. Every row goes, also those of other files.
    imports: int


@dataclass(frozen=True, slots=True)
class VoiceProfile:
    """A voice that can hold a share of the removed recording. Nobody can take the share out."""

    id: str
    name: str


@dataclass(frozen=True, slots=True)
class EarlierRestore:
    """The tree that an earlier restore left beside the vault. It ends with the old volume."""

    id: str
    name: str
    date: str


@dataclass(frozen=True, slots=True)
class ReplacedSource:
    """A Source that the item replaced. It stays out of every reply, and the way from it to the item ends."""

    reference: str
    #: The live pages that have this reference, and those that cite it.
    pages: tuple[str, ...]
    cited_by: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Findings:
    """Everything that the plan of one removal rests on."""

    item: ItemSet
    lines: tuple[Line, ...]
    mentions: tuple[Mention, ...]
    citations: tuple[Citation, ...]
    #: Places that hold something that nobody can read here. A table stands for all its rows.
    unread: tuple[Place, ...]
    #: Each page with a text that is too short to be searched, once for each such text.
    unsearched: tuple[str, ...]
    collections: tuple[ImportedCollection, ...]
    voices: tuple[VoiceProfile, ...]
    earlier_restores: tuple[EarlierRestore, ...]
    replaced: tuple[ReplacedSource, ...]
    #: The undo bundles that hold a page of the item, each with its files. They go without a question.
    bundles: Mapping[str, tuple[Place, ...]]
    #: Files and rows about the item alone, such as its custody. They are parts of it.
    item_state: frozenset[Place]
    #: Saved replies, served context and records of recent saves that hold the item. They go without a question.
    answers: frozenset[Place]
    #: The rows with words of the item in the collections that imported it.
    imported: frozenset[Place]
    #: The entries about the item on each listing page.
    cut: Mapping[str, tuple[Entry, ...]]
    #: The new bytes of each page or record that stays with less in it: copied words, and the item's layout lines.
    changed: Mapping[Place, bytes]
    #: The new values of each row that stays with less in it, such as the sum of a group that loses a face.
    rows: Mapping[Place, Mapping[str, object]]
    #: The earlier paths of the item where no other page is now.
    earlier_names: frozenset[str]
    #: The phrases of the item, which the carry searches for as well.
    phrases: Phrases
    #: Why the state cannot be carried, as `cell_remove_carry` says it.
    blockers: Mapping[Code, tuple[Place, ...]] = field(default_factory=lambda: MappingProxyType({}))

    def occurrences(self) -> Iterator[Occurrence]:
        for line in self.lines:
            yield from line.members


class LineIds:
    """The ids of one case. Without the case code nobody can test a guessed path or text against one."""

    def __init__(self, code: bytes, item_digest: str) -> None:
        if len(code) < 16:
            raise ValueError("the case code needs 128 random bits")
        self._code, self._item = code, item_digest

    def of(self, what: str, identity: Iterable[str], content: str) -> str:
        """The id of one place: where it is, the digest of its content, and the digest of the item."""
        return self._digest([what, list(identity), content, self._item])

    def group(self, ids: Iterable[str]) -> str:
        return self._digest(["group", sorted(ids)])

    def listing(self, ids: Iterable[str]) -> str:
        """The code of a plan's whole list of lines, which an answer for all remaining lines names."""
        return self._digest(["listing", sorted(ids)])

    def plan(self, value: Any) -> str:
        """The digest that the owner approves. Without the case code nobody can test a guessed text against it."""
        return self._digest(["plan", value])

    def _digest(self, value: list[Any]) -> str:
        return hmac.new(self._code, json.dumps(value).encode(), hashlib.sha256).hexdigest()


def find(
    folders: Folders, item: str, *, code: bytes, note: str | None = None, given_up: frozenset[str] = frozenset(),
) -> Findings:
    """Everything that holds or names the item. `code` is the case code, and `note` names the request note.

    `given_up` is for a second look: the vault paths of the Trash copies outside the set that the owner lets go. An
    original that only such a copy shares with the item then goes too. No line id depends on it. Raises `PlanRefused`.
    """
    with opened(folders) as index:
        return find_in(index, item, code=code, note=note, given_up=given_up)


def find_in(
    index: Index, item: str, *, code: bytes, note: str | None = None, given_up: frozenset[str] = frozenset(),
) -> Findings:
    """`find` for an account that is open already."""
    from . import cell_remove_goes, cell_remove_rebuilt

    folders = index.cell.folders
    item_set = set_of(index, item, note=note, given_up=given_up)
    findings = _Search(index, item_set, LineIds(code, item_set.digest), note).read()
    groups, rows = cell_remove_rebuilt.face_groups(folders, findings.item_state)
    findings = replace(findings, item_state=findings.item_state | groups, rows=MappingProxyType(rows))
    examined = cell_remove_carry.examine(folders, cell_remove_goes.removal(folders, findings), owners_files=True)
    # The carry names each place that it will not take unanswered. What the search read there says which words stay.
    named = {mention.place: mention for mention in findings.mentions}
    for place in examined.blockers.pop(Code.NAMES_ITEM, ()):
        named.setdefault(place, Mention(place, ()))
    return replace(
        findings,
        mentions=tuple(named[place] for place in sorted(named)),
        blockers=MappingProxyType({reason: tuple(sorted(places)) for reason, places in examined.blockers.items()}),
    )


# ------------------------------------------------------------------------------------------------------- reading a place


@dataclass(frozen=True, slots=True)
class _Hit:
    """What the texts of one place hold."""

    found: Found | None
    names: tuple[str, ...]


def _plain_strings(value: Any) -> Iterator[str]:
    """Every string in the value of a field, as it is written."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping | list):
        for each in value.values() if isinstance(value, Mapping) else value:
            yield from _plain_strings(each)


def _sha256(data: bytes | str) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8", "surrogatepass")).hexdigest()


def _day(moment: float) -> str:
    return dt.datetime.fromtimestamp(moment, dt.UTC).date().isoformat()


def _oldest(*days: str | None) -> str | None:
    return min((day for day in days if day), default=None)


@dataclass(slots=True)
class _Save:
    """One accepted save with its rows and files."""

    place: Place
    seq: Any
    command: str
    open: bool
    accepted: float | None
    arguments: Any
    pins: tuple[str, ...]
    texts: list[str]
    title: str = ""
    rows: list[Place] = field(default_factory=list)
    files: list[str] = field(default_factory=list)


class _Search:
    """One pass over the account."""

    def __init__(self, index: Index, item: ItemSet, ids: LineIds, note: str | None) -> None:
        self.index, self.cell, self.item, self.ids = index, index.cell, item, ids
        self.ours = item.paths()
        self.pages = {path for path in self.ours if path in index.pages}
        identity = None if note is None else memory_refs.parse_memory_ref(note) or memory_refs.normalize_id(note)
        #: The request note. Each answer changes it, so only its lines with words of the item count.
        self.note = None if note is None else next(
            (path for path in (index.by_id.get(identity, []) if identity else [note])
             if path in index.pages and not index.pages[path].trashed), None)
        #: A path that another page or file has now would name that one.
        logged = cell_remove_carry.earlier_paths(self.cell.folders, item.paths())
        others = {plain(str(page.original)) for path, page in index.pages.items()
                  if path not in self.ours and page.original is not None}
        # An original that only the media store holds has no file here, and other state still names its path.
        stored = {path for path in item.offloaded if plain(path) not in others}
        self.earlier = frozenset(path for path in {*item.earlier_paths, *stored, *logged} if path not in self.cell.sizes)
        self.owned = {plain(path) for path in self.ours | self.earlier}
        self.phrases, self.unsearched = self._phrases()
        self.sizes: dict[int, set[str]] = {}
        originals_of = [each for each in item.members if each.place.tree is Tree.VAULT and each.place.path in self.cell.on_disk
                        and each.place.path not in self.pages and each.kind in (Kind.ORIGINAL, Kind.TRASH_COPY)
                        and not each.place.path.endswith(trash_metadata.METADATA_SUFFIX)]
        known = {(self.cell.sizes[each.place.path], each.sha256) for each in originals_of}
        known |= {(binding.size, binding.sha256) for path in self.pages
                  if (binding := index.pages[path].binding) is not None}
        known |= {(self.cell.sizes[path], self.cell.sha256(path)) for path in item.shared
                  if path in self.cell.on_disk and path not in index.pages}
        for size, digest in known:
            if size:
                self.sizes.setdefault(size, set()).add(digest)
        # The digest of an original that another filing shares names that filing too.
        shared = {self.cell.sha256(path) for path in item.shared if path in self.cell.on_disk and path not in index.pages}
        self.names = Names(self.ours | self.earlier, item.identities | {each.sha256 for each in originals_of} - shared)
        self.title = words(item.title)
        self.title_mark = max((word for word in self.title), key=len, default="")
        self.found: dict[str, Occurrence] = {}
        self.mentions: dict[Place, Mention] = {}
        self.citations: dict[Citation, None] = {}
        self.unread: dict[Place, None] = dict.fromkeys(item.unread)
        self.bundles: dict[str, tuple[Place, ...]] = {}
        self.item_state: set[Place] = set()
        self.answers: set[Place] = set()
        #: What the store keeps of each save of the save core, by the save's token, and the saves that name the item.
        self.core: dict[str, list[Place]] = {}
        self.core_named: set[str] = set()
        self.imported: set[Place] = set()
        self.cut: dict[str, tuple[Entry, ...]] = {}
        self.changed: dict[Place, bytes] = {Place(Tree.VAULT, path): body for path, body in item.cleared.items()}
        self.collections = self._imported()
        #: The live Sources that the item replaced, by their pages, and what cites each of them.
        self.replaced: dict[str, tuple[str, ...]] = {}
        self.replaced_cited: dict[str, dict[str, None]] = {}
        #: The stored pages whose file holds something else, with the words that only the file has.
        self.outside: dict[str, tuple[str, _Hit, str]] = {}
        self.saves: dict[Any, _Save] = {}
        #: The files of the state folder that were read with a save or as a held edit.
        self.claimed: set[str] = set()
        self.histories = {
            compiled_history.history_dir(memory_refs.memory_ref(page.identity) if page.identity
                                         else context_refs.vault_ref(page.path)): page.path
            for page in index.pages.values() if not page.trashed
        }
        self.subjects = cell_remove_listing.Subjects(index, self.ours, item.earlier_paths)

    def _phrases(self) -> tuple[Phrases, tuple[str, ...]]:
        """The phrases of each text of each page of the set: what stands before, in and behind its extracted text."""
        from . import preserve

        texts, owners = [], []
        for path in sorted(self.pages):
            body = vault.parse_frontmatter(self.cell.body(path).decode("utf-8", "replace"))[1].replace("\r\n", "\n")
            bounds = preserve.extracted_text_bounds(body)
            for text in (body,) if bounds is None else (body[:bounds[0]], body[bounds[0]:bounds[1]], body[bounds[1]:]):
                if words(text):
                    texts.append(text)
                    owners.append(path)
        found = Phrases(texts)
        return found, tuple(owners[at] for at in found.unsearched)

    def _imported(self) -> list[tuple[str, str, bool, list[str]]]:
        """The collections that imported an original of the item: id, page, whether it can be emptied, and its jobs."""
        digests = {digest for sums in self.sizes.values() for digest in sums}
        jobs: dict[str, list[str]] = {}
        ours: set[str] = set()
        for job, collection, binding in self.cell.query(
            "import_jobs", "SELECT job_id, collection_id, binding_json FROM import_jobs ORDER BY job_id"
        ):
            jobs.setdefault(collection, []).append(f"{job}:{_sha256(binding)}")
            source = json.loads(binding).get("source")
            if isinstance(source, dict) and (
                memory_refs.parse_memory_ref(source.get("ref")) in self.item.identities or source.get("sha256") in digests
            ):
                ours.add(collection)
        return [
            (collection, page, bool(derived), jobs[collection]) for collection, page, derived in self.cell.query(
                "collections", "SELECT collection_id, manifest_path, derived FROM collections ORDER BY collection_id"
            ) if collection in ours
        ]

    # ---------------------------------------------------------------------------------------------------------- the pass

    def read(self) -> Findings:
        self._corrections()
        self._vault()
        self._held_edits()
        self._state()
        self._core_saves()
        voices = self._voices()
        collections = tuple(
            ImportedCollection(self.ids.of("collection", [collection], _sha256(json.dumps(jobs))), collection, page,
                               can_empty, len(jobs))
            for collection, page, can_empty, jobs in self.collections)
        self._note_history()
        lines = self._lines()
        self._check_ids(lines, [(each.id, Place(Tree.VAULT, each.page)) for each in collections]
                        + [(each.id, Place(Tree.STATE, voice_profiles.FILENAME)) for each in voices])
        return Findings(
            item=self.item, lines=lines, mentions=tuple(self.mentions.values()),
            citations=tuple(self.citations), unread=tuple(sorted({*self.unread, *self.index.unread})),
            unsearched=self.unsearched,
            collections=collections, voices=voices, earlier_restores=self._earlier_restores(),
            replaced=tuple(ReplacedSource(reference, pages, tuple(self.replaced_cited.get(reference, ())))
                           for reference, pages in sorted(self.replaced.items())),
            bundles=MappingProxyType(self.bundles), item_state=frozenset(self.item_state), answers=frozenset(self.answers),
            imported=frozenset(self.imported),
            cut=MappingProxyType(self.cut), changed=MappingProxyType(self.changed), earlier_names=self.earlier, phrases=self.phrases,
            rows=MappingProxyType({}),
        )

    def _look(self, texts: Iterable[str]) -> _Hit:
        """What these texts hold, each for itself."""
        phrases: set[int] = set()
        passages: dict[str, None] = {}
        names: dict[str, None] = {}
        other = 0
        for text in texts:
            found = self.phrases.read(text)
            phrases |= found.phrases
            passages.update(dict.fromkeys(found.passages))
            other += found.other_words
            names.update(dict.fromkeys(self.names.matches(text)))
            if self.title_mark and self.title_mark in unicode_forms.normalize("NFKC", text).casefold() \
                    and holds_words(text, self.title):
                names[self.item.title] = None
        return _Hit(Found(frozenset(phrases), tuple(passages), other) if phrases else None, tuple(names))

    def _add(
        self, kind: PlaceKind, places: Iterable[Place], title: str, hit: _Hit, *, identity: Iterable[str], content: str,
        why: Why | None = None, **more: Any,
    ) -> None:
        """Keep a place that the owner answers for. A place with the same id is the same place."""
        name = self.ids.of(kind, identity, content)
        reason = why or Why.PHRASE
        new = Occurrence(name, kind, reason, tuple(places), title, hit.found, more.pop("known_by", None), **more)
        known = self.found.get(name)
        if known is not None:
            new = replace(known, places=tuple(dict.fromkeys((*known.places, *new.places))),
                          goes=tuple(dict.fromkeys((*known.goes, *new.goes))), entries=known.entries + new.entries,
                          known_by=_oldest(known.known_by, new.known_by))
        self.found[name] = new

    def _mention(self, place: Place, names: tuple[str, ...]) -> None:
        if names:
            before = self.mentions.get(place)
            self.mentions[place] = Mention(place, tuple(dict.fromkeys((*(before.names if before else ()), *names))))

    def _changed_on(self, path: str) -> str | None:
        """The day of the last change of a file of the vault. Its text was there by then."""
        return _day((self.cell.root / path).stat().st_mtime) if path in self.cell.on_disk else None

    # --------------------------------------------------------------------------------------------------------- the vault

    def _corrections(self) -> None:
        """The receipts that name the item. The one about the item goes with it. One that the item made stays, because it
        keeps the replaced Source out of every reply."""
        root = self._below_vault(source_corrections.receipt_root(self.cell.root))
        for path in self.cell.below(root):
            receipt = self._json(path)
            if not isinstance(receipt, dict):
                continue
            old, new = receipt.get("old_ref"), receipt.get("new_ref")
            if memory_refs.parse_memory_ref(old) in self.item.identities:
                self.item_state.add(Place(Tree.VAULT, path))
            elif memory_refs.parse_memory_ref(new) in self.item.identities:
                self.replaced[str(old)] = tuple(
                    page for page in self.index.by_id.get(memory_refs.parse_memory_ref(old), ())
                    if not self.index.pages[page].trashed)

    def _below_vault(self, path: Path) -> str:
        return path.relative_to(self.cell.root).as_posix()

    def _json(self, path: str) -> Any:
        try:
            return json.loads(self.cell.body(path))
        except (OSError, ValueError):
            self.unread[Place(Tree.VAULT, path)] = None
            return None

    def _vault(self) -> None:
        runs = self._below_vault(curation.CurationStore(self.cell.root).root)
        history = compiled_history.history_root()
        layout = relayout_record.record_rel(self.cell.root)
        bundles: dict[str, list[str]] = {}
        for path in self.cell.ordered:
            place = Place(Tree.VAULT, path)
            if (path in self.ours or path in self.item.shared and path not in self.index.pages or place in self.item_state
                    or state_families.fate(Tree.VAULT, path) in (Fate.LEFT, Fate.STOPS)):
                continue
            if path == layout:
                self._layout_record(path)
            elif path.startswith(f"{runs}/"):
                bundles.setdefault(f"{runs}/{path[len(runs) + 1:].split('/')[0]}", []).append(path)
            elif path.startswith(f"{history}/"):
                self._history(path)
            elif cell_remove_listing.is_listing(self.index, path):
                self._listing(path)
            elif originals.is_note_path(path):
                self._page(self.index.pages[path])
            else:
                self._file(place, self.cell.root / path)
        for run, files in bundles.items():
            self._bundle(run, files)

    def _text_of(self, path: str) -> str | None:
        try:
            return self.cell.body(path).decode("utf-8")
        except (OSError, UnicodeDecodeError):
            self.unread[Place(Tree.VAULT, path)] = None
            return None

    def _layout_record(self, path: str) -> None:
        """The layout record keeps the old and the new path of each page that a new layout moved."""
        try:
            # Both paths of such a line are the item's, so a page that took an old path later loses no line here.
            paths = {plain(each) for each in self.ours | self.item.earlier_paths}
            kept = relayout_record.without_pages(self.cell.body(path), self.item.identities, paths)
        except (OSError, OpError):
            self.unread[Place(Tree.VAULT, path)] = None
            return
        if kept is not None:
            self.changed[Place(Tree.VAULT, path)] = kept

    def _page(self, page: PageFacts) -> None:
        """One page that stays, as it will stay."""
        path, place = page.path, Place(Tree.VAULT, page.path)
        cleared = self.item.cleared.get(path)
        text = self._text_of(path) if cleared is None else cleared.decode("utf-8")
        if text is None:
            return
        fields, body = self._fields(text)
        hit = self._look_at_page(text, fields)
        self._mention(place, hit.names)
        unsure = place in self.item.unsure
        if hit.found or unsure:
            lines = self._lines_in(text) if path == self.note else []
            content = _sha256("\n".join(lines) if lines else text)
            kind = PlaceKind.TRASH_COPY if page.trashed else PlaceKind.PAGE
            self._add(
                kind, [place], str(fields.get("title") or PurePosixPath(path).stem), hit, identity=[path], content=content,
                why=Why.UNSURE if unsure else None, known_by=self._changed_on(path),
                goes=self._with_companions(page) if page.trashed else (),
            )
        if not page.trashed:
            self._cites(page, fields, body)
        if cleared is None and self.cell.stored(path) and path in self.cell.on_disk:
            self._compare_file(path, text, hit)

    def _fields(self, text: str) -> tuple[dict[str, Any], str]:
        try:
            fields, body, _ = vault.parse_frontmatter(text)
        except vault.FrontmatterError:
            return {}, text
        return fields, body

    def _look_at_page(self, text: str, fields: Mapping[str, Any]) -> _Hit:
        """The page as it is written. A header with an escape is read by its values too."""
        hit = self._look([text])
        if "\\" not in text.partition("\n---")[0]:
            return hit
        inner = self._look(strings(fields))
        new = inner.found is not None and (hit.found is None or inner.found.phrases - hit.found.phrases)
        found = self._look([text, *strings(fields)]).found if new else hit.found
        return _Hit(found, tuple(dict.fromkeys((*hit.names, *inner.names))))

    def _compare_file(self, path: str, stored: str, hit: _Hit) -> None:
        """The file of a stored page is a copy of it, or an edit from outside that the store has not taken."""
        raw = (self.cell.root / path).read_bytes()
        if raw == stored.encode("utf-8"):
            return
        try:
            there = self._look([raw.decode("utf-8")])
        except UnicodeDecodeError:
            self.unread[Place(Tree.VAULT, path)] = None
            return
        more = there.found is not None and (hit.found is None or there.found.phrases - hit.found.phrases)
        self.outside[path] = _sha256(raw), there if more else _Hit(None, there.names), self._title_of(path)

    def _title_of(self, path: str) -> str:
        fields = fields_of(self.cell.body(path)) if path in self.index.pages else None
        return str((fields or {}).get("title") or PurePosixPath(path).stem)

    def _with_companions(self, page: PageFacts) -> tuple[Place, ...]:
        """A deleted page with its own record, its links and the original that the same deletion took."""
        found = [page.path, page.path + trash_metadata.METADATA_SUFFIX, page.path + reserved_paths.RELATIONS_FILE_SUFFIX]
        if page.original is not None:
            folder = PurePosixPath(page.path).parent.as_posix()
            for path in self.cell.below(folder):
                if path not in self.index.pages and not path.endswith(trash_metadata.METADATA_SUFFIX) and \
                        self.index.origin(path) == plain(page.original):
                    found += [path, path + trash_metadata.METADATA_SUFFIX]
        return tuple(Place(Tree.VAULT, path) for path in found if path in self.cell.sizes and path not in self.ours)

    def _history(self, path: str) -> None:
        """One kept version of a page."""
        place, entry = Place(Tree.VAULT, path), self._json(path)
        if entry is None:
            return
        hit = self._look(strings(entry))
        self._mention(place, hit.names)
        if hit.found is None:
            return
        page = self.histories.get(PurePosixPath(path).parent.as_posix())
        name = PurePosixPath(path).stem
        day = f"{name[:4]}-{name[4:6]}-{name[6:8]}" if registry_history.VERSION_RE.match(name) else self._changed_on(path)
        content, identity = _sha256(self.cell.body(path)), path
        if page is not None and page == self.note:
            content, identity = _sha256("\n".join(line for text in strings(entry) for line in self._lines_in(text))), page
        self._add(PlaceKind.HISTORY, [place], self._title_of(page) if page else name, hit, identity=[identity],
                  content=content, known_by=day, goes=(place,), page=page)

    def _lines_in(self, text: str) -> list[str]:
        found = self.phrases.find(text)
        return [] if found is None else _lines_with(text, found)

    def _note_history(self) -> None:
        """A kept version of the request note with the same words as the note is one place with the note, because every
        answer that the owner writes makes another version."""
        note = next((each for each in self.found.values() if each.kind is PlaceKind.PAGE
                     and each.places[0].path == self.note), None)
        if note is None or self.note is None:
            return
        text = self._text_of(self.note) or ""
        same = self.ids.of(PlaceKind.HISTORY, [self.note], _sha256("\n".join(self._lines_in(text))))
        kept = self.found.pop(same, None)
        if kept is not None:
            self.found[note.id] = replace(note, places=note.places + kept.places,
                                          known_by=_oldest(note.known_by, kept.known_by))

    def _listing(self, path: str) -> None:
        """A page that the product writes to list pages and events. The entries about the item are parts of it."""
        place, text = Place(Tree.VAULT, path), self._text_of(path)
        if text is None:
            return
        ours, apart, names = [], [], ()
        for entry in cell_remove_listing.entries_of(self.index, path, text):
            owner = self.subjects.owner(entry)
            if owner is Owner.ITEM:
                ours.append(entry)
                continue
            hit = self._look([entry.text, *_machine_lines(entry.text)])
            names += hit.names
            if hit.found or owner is Owner.UNSURE:
                apart.append(entry)
                self._add(PlaceKind.LISTING_ENTRY, [place], entry.title, hit, identity=[],
                          content=_sha256(unicode_forms.normalize("NFC", entry.text).strip()),
                          why=Why.UNSURE if owner is Owner.UNSURE else None, known_by=entry.date, entries=(entry,))
        if ours:
            self.cut[path] = tuple(ours)
        rest = self._look([cell_remove_listing.without(text, ours + apart)])
        if rest.found:
            # Words that run over the end of one entry into the next belong to no entry.
            self._add(PlaceKind.PAGE, [place], PurePosixPath(path).stem, rest, identity=[path],
                      content=_sha256("\n".join(rest.found.passages)), known_by=self._changed_on(path))
        self._mention(place, tuple(dict.fromkeys((*names, *rest.names))))

    def _bundle(self, run: str, files: list[str]) -> None:
        """The undo data of one curation run. It is one place, because a part of it undoes nothing."""
        texts, sums, holds = [], [], False
        for path in files:
            value = self._json(path)
            sums.append([path.removeprefix(run), self.cell.sha256(path)])
            if value is None:
                continue
            for text in strings(value):
                texts.append(text)
                if text.startswith("---"):
                    fields = fields_of(text.encode("utf-8", "replace"))
                    holds = holds or bool(fields) and memory_refs.read_identity(fields).id in self.item.identities
        places = tuple(Place(Tree.VAULT, path) for path in files)
        if holds:
            self.bundles[run] = places
            return
        hit = self._look(texts)
        for place in places:
            self._mention(place, hit.names)
        if hit.found:
            self._add(PlaceKind.UNDO_BUNDLE, places, PurePosixPath(run).name, hit, identity=[run],
                      content=_sha256(json.dumps(sums)), known_by=self._changed_on(files[0]), goes=places)

    # ---------------------------------------------------------------------------------------------------------- citations

    def _named(self, page: PageFacts, target: str) -> list[str]:
        """The pages that a link, a reference or a path names. A file stands for the pages that file it."""
        bare = target.strip().removeprefix("[[").removesuffix("]]").split("|", 1)[0].split("#", 1)[0].strip()
        if not bare:
            return []
        if (identity := memory_refs.parse_memory_ref(bare)) is not None:
            return self.index.by_id.get(identity, [])
        bare = context_refs.parse_ref(bare, "vault/") or bare
        filed = [path for path in self.index.filed.get(plain(bare), ()) if not self.index.pages[path].trashed]
        if not filed:
            if named := self.index.named_by(page, bare):
                return named
            filed = [path for path in self.index.claimants(link_key(bare)) if not self.index.pages[path].trashed]
        # A file that another page files too is cited through that page.
        return filed if all(path in self.pages for path in filed) else []

    def _cites(self, page: PageFacts, fields: Mapping[str, Any], body: str) -> None:
        """Each citation on a page that its owner can edit. A plain link in prose is none, and may stay."""
        if page.path == self.note:
            return
        editable = (vault.in_append_only_tree(page.path) is None
                    and ownership.classify(page.path) is ownership.Ownership.PAGE)
        for name, value in fields.items():
            if name in page_lineage.FIELDS:
                continue
            for text in _plain_strings(value):
                if text.startswith("[[") or "/" in text:
                    self._cite(page, text, CitationForm.FIELD, name, editable)
        for relation in markdown_relations.scan_markdown_relations(body, include_legacy=True).candidates:
            if relation.grammar_valid:
                self._cite(page, relation.target, CitationForm.RELATION, relation.kind, editable)
        for number, line in enumerate(body.splitlines(), start=1):
            for token in context_refs.ARTIFACT_REFERENCE_TOKEN.finditer(line):
                form = (CitationForm.EMBED if line[:token.start()].endswith("!")
                        else CitationForm.ANCHOR if "#" in token[0].split("|", 1)[0] else None)
                self._cite(page, token[0], form, str(number), editable)
            for token in _EMBEDDED_FILE.finditer(line):
                self._cite(page, token[1], CitationForm.EMBED, str(number), editable)

    def _cite(self, page: PageFacts, target: str, form: CitationForm | None, where: str, editable: bool) -> None:
        if "\n" in target or not target.strip():
            return
        named = self._named(page, target)
        if any(path in self.pages for path in named):
            self._mention(Place(Tree.VAULT, page.path), (target.strip(),))
            if form is not None and editable:
                self.citations[Citation(page.path, form, where)] = None
        for reference, pages in self.replaced.items():
            if page.path not in pages and not set(pages).isdisjoint(named):
                self.replaced_cited.setdefault(reference, {})[page.path] = None

    # ------------------------------------------------------------------------------------------------- held edits and state

    def _held_edits(self) -> None:
        """The edits from outside that were set aside, in the store, as saved files and in the file of a page."""
        taken = self.item.other_places()
        for place, path, body in self.cell.held_edits():
            there = self.outside.get(path)
            same = there is not None and there[0] == _sha256(body or b"")
            if same:
                del self.outside[path]
            if place not in taken:
                self._held_edit(place, path, body or b"", restores=path if same else None)
        for path, (digest, hit, title) in self.outside.items():
            place = Place(Tree.VAULT, path)
            self._mention(place, hit.names)
            if hit.found:
                self._add(PlaceKind.HELD_EDIT, [place], title, hit, identity=["file", path], content=digest,
                          known_by=self._changed_on(path), restores=path)
        for place, file, _paths in held_exports(self.cell.folders):
            self.claimed.add(place.path)
            if place not in taken:
                self._held_edit(place, place.path, file.read_bytes(), day=_day(file.stat().st_mtime))

    def _held_edit(self, place: Place, path: str, body: bytes, *, restores: str | None = None, day: str | None = None) -> None:
        try:
            hit = self._look([body.decode("utf-8")])
        except UnicodeDecodeError:
            hit = _Hit(None, ())
            self.unread[place] = None
        self._mention(place, hit.names)
        unsure = place in self.item.unsure
        if hit.found or unsure:
            fields = fields_of(body) or {}
            self._add(PlaceKind.HELD_EDIT, [place], str(fields.get("title") or PurePosixPath(path).stem), hit,
                      identity=[path], content=_sha256(body), why=Why.UNSURE if unsure else None, known_by=day,
                      goes=(place,), restores=restores)

    def _state(self) -> None:
        """Everything beside the vault that a carry takes."""
        folders = self.cell.folders
        if (folders.state / _INTAKE.path).is_file():
            self.claimed.add(_INTAKE.path)
            self._guarded(_INTAKE, self._intake)
        for tree, root in folders.trees():
            if tree is Tree.VAULT:
                continue
            for name, entry in cell_remove_carry.walk(root, folders.state.resolve() if tree is Tree.HOST else None):
                if (not entry.is_file(follow_symlinks=False) or state_families.fate(tree, name) is not Fate.CARRIED
                        or state_families.database_name(name) != name or tree is Tree.STATE and name in self.claimed):
                    continue
                self._file(Place(tree, name), Path(entry.path))

    def _core_saves(self) -> None:
        """A save of the core goes whole: its journal, its outcome and its result. A check of the saves that finds one of
        them alone reports a damaged save."""
        journals = {PurePosixPath(place.path).name.partition(".")[0] for place in self.answers
                    if place.tree is Tree.STATE and place.path.startswith(save_audit.JOURNAL_DIRNAME + "/")}
        self.answers.update(row for token in journals | self.core_named for row in self.core.get(token, ()))

    def _guarded(self, place: Place, read: Callable[[], None]) -> None:
        """Name a place that cannot be read, and go on with the others. The carry refuses a damaged one."""
        try:
            read()
        except (OSError, sqlite3.Error):
            self.unread[place] = None

    def _file(self, place: Place, path: Path) -> None:
        self._guarded(place, lambda: self._read_file(place, path))

    def _read_file(self, place: Place, path: Path) -> None:
        """A file that is no page: a database, a text, a copy of the item's original, or something unreadable."""
        size = self.cell.sizes[place.path] if place.tree is Tree.VAULT else path.stat().st_size
        stored = place.tree is Tree.VAULT and self.cell.stored(place.path)
        if not stored and cell_remove_carry.is_database(path):
            self._rows(place)
            return
        trashed = place.tree is Tree.VAULT and trash_metadata.is_inside_trash(place.path)
        kind = (PlaceKind.TRASH_COPY if trashed and not place.path.endswith(trash_metadata.METADATA_SUFFIX)
                else PlaceKind.FILE if place.tree is Tree.VAULT
                and reserved_paths.classify_logical(place.path).descriptor_id is None
                and not place.path.endswith(trash_metadata.METADATA_SUFFIX) else PlaceKind.OTHER_STATE)
        record = Place(place.tree, place.path + trash_metadata.METADATA_SUFFIX)
        goes = (place, *([record] if record.path in self.cell.sizes else [])) if kind is PlaceKind.TRASH_COPY else ()
        more = {"identity": [place.tree, place.path], "known_by": None if stored else _day(path.stat().st_mtime),
                "goes": goes}
        if size in self.sizes and (digest := self._sum(place, path, stored)) in self.sizes[size]:
            self._add(kind, [place], PurePosixPath(place.path).name, _Hit(None, ()), content=digest, why=Why.SAME_FILE, **more)
            return
        texts = self._texts(place, path, size, stored)
        if texts is None:
            if not self._has_page(place):
                self.unread[place] = None
            return
        if place.tree is not Tree.VAULT or kind is PlaceKind.OTHER_STATE:
            value = texts[0] if isinstance(texts, tuple) and texts else None
            if state_families.is_about_one(place.tree, place.path) and isinstance(value, dict) and any(
                self._is_item(each) for each in value.values()
            ):
                self.item_state.add(place)
                return
        hit = self._look(text for value in texts for text in strings(value))
        if state_families.holds_answers(place.tree, place.path) and (hit.found or hit.names):
            self.answers.add(place)
            return
        self._mention(place, hit.names)
        if hit.found:
            self._add(kind, [place], PurePosixPath(place.path).name, hit, content=self._sum(place, path, stored), **more)

    def _sum(self, place: Place, path: Path, stored: bool) -> str:
        return self.cell.sha256(place.path) if stored else cell_remove_carry.sha256_of(path)

    def _texts(self, place: Place, path: Path, size: int, stored: bool) -> Iterable[Any] | None:
        """The decoded value of a text file, or its pieces when it is large. None for a file that is no text."""
        if stored or size <= _WHOLE:
            body = self.cell.body(place.path) if stored else path.read_bytes()
            try:
                return () if not body else (decoded(body.decode("utf-8")),) if b"\x00" not in body else None
            except UnicodeDecodeError:
                return None
        with path.open("rb") as stream:
            head = stream.read(_SHARED)
        if b"\x00" in head or not _starts_as_text(head):
            return None
        if head.lstrip()[:1] in (b"{", b"["):
            try:
                return (decoded(path.read_text(encoding="utf-8")),)
            except UnicodeDecodeError:
                return None
        return _Pieces(path)

    def _has_page(self, place: Place) -> bool:
        """Whether this is an original whose text stands on the page that files it, or the shared bytes of one."""
        from . import original_pool

        if place.tree is not Tree.VAULT:
            return False
        if self.index.filed.get(plain(place.path)):
            return True
        if trash_metadata.is_inside_trash(place.path) and (origin := self.index.origin(place.path)) is not None:
            return bool(self.index.filed.get(origin))
        digest = PurePosixPath(place.path).name
        return digest in self.index.by_digest and original_pool.object_path(self.cell.root, digest) == self.cell.root / place.path

    def _is_item(self, value: object) -> bool:
        """Whether a whole value is a path, an id or a reference of the item."""
        if not isinstance(value, str) or not value:
            return False
        identity = memory_refs.parse_memory_ref(value) or memory_refs.normalize_id(value)
        return identity in self.item.identities if identity is not None else plain(value) in self.owned

    def _rows(self, place: Place) -> None:
        """Every row of a database that a carry copies. One that a person sent is copied as one file, whole."""
        root = dict(self.cell.folders.trees())[place.tree]
        of_service = state_families.is_database(place.tree, place.path)
        about_one = of_service and state_families.is_about_one(place.tree, place.path)
        answers = of_service and state_families.holds_answers(place.tree, place.path)
        emptied = {collection: derived_rows.tables_prefix(collection) for collection, *_ in self.collections}
        records = place.tree is Tree.VAULT or place == _STORE or place.path == derived_rows.FILENAME
        for row, values in cell_remove_carry.rows_that_stay(root, place, self._base()):
            if place == _STORE and row.table in ("store_pages", "store_held"):  # nosemgrep: ep-word-membership -- store schema
                continue
            if about_one and any(self._is_item(value) for value in values.values()):
                self.item_state.add(row)
                continue
            hit = self._look(self._row_texts(row, values))
            if place == _STORE and row.table == "store_meta" and (save := _CORE_SAVE.fullmatch(str(values["key"]))):
                self.core.setdefault(save[1], []).append(row)
                if hit.found or hit.names:
                    self.core_named.add(save[1])
                continue
            if answers and (hit.found or hit.names):
                self.answers.add(row)
                continue
            self._mention(row if of_service else Place(place.tree, place.path), hit.names)
            if hit.found is None:
                continue
            if values.get("collection_id") in emptied or row.table.startswith(tuple(emptied.values())):
                # The rows of a collection that imported the item have one line, and it is about the whole collection.
                self.imported.add(row)
                continue
            registered = row.table in store_guard.REGISTRY
            kind = (PlaceKind.RECORD_VERSION if records and (not registered or store_guard.holds_records(row.table))
                    else PlaceKind.OTHER_STATE)
            self._add(kind, [row], self._row_title(row, values), hit, identity=[row.tree, row.path, row.table, row.row],
                      content=_sha256(repr(sorted(values.items()))))

    def _row_texts(self, row: Place, values: Mapping[str, object]) -> Iterator[str]:
        for value in values.values():
            if isinstance(value, bytes):
                try:
                    value = value.decode("utf-8")
                except UnicodeDecodeError:
                    self.unread[Place(row.tree, row.path, row.table)] = None
                    continue
            if isinstance(value, str) and value:
                yield from strings(value)

    def _row_title(self, row: Place, values: Mapping[str, object]) -> str:
        """The collection page and the key of a Records row, or the name of the table."""
        number = values.get("row_id")
        found = self.cell.query(
            "item_rows", "SELECT c.manifest_path, r.item_key FROM item_rows r JOIN collections c USING (collection_id) "
                         "WHERE r.row_id = ?", number) if isinstance(number, int) else []
        return f"{PurePosixPath(found[0][0]).stem}: {found[0][1]}" if found else row.table

    def _base(self) -> Removal:
        return Removal(pages=self.ours, names=self.earlier, identities=self.item.identities, going=self.item.other_places())

    # -------------------------------------------------------------------------------------------------------- kept saves

    def _intake(self) -> None:
        """Each accepted save with its title, its receipts and its files. A refused one may go, and a waiting one is work
        that the service still owes."""
        from .write_intake_kept import REDEEMING

        side: list[tuple[object, Place]] = []
        keys: dict[object, list[str]] = {}
        titles: dict[object, str] = {}
        for row, values in cell_remove_carry.rows_that_stay(self.cell.folders.state, _INTAKE, self._base()):
            if row.table == "intake":  # nosemgrep: ep-word-membership -- the table of the intake schema.
                texts = list(self._row_texts(row, values))
                accepted = values.get("accepted_at")
                self.saves[values["id"]] = _Save(
                    row, values["seq"], str(values["command"]), values["state"] in (*write_intake._OPEN_STATES, REDEEMING),  # noqa: SLF001 - the owner of the states
                    accepted if isinstance(accepted, float) else None, values.get("arguments"),
                    write_intake_pins.pinned_ids(values.get("file_states")), texts,
                )
                continue
            owner = values.get("receipt_id", values.get("seq"))
            if owner is not None:
                side.append((owner, row))
                if isinstance(values.get("title"), str):
                    titles[owner] = str(values["title"])
                if isinstance(values.get("key"), str):
                    keys.setdefault(owner, []).append(str(values["key"]))
            else:
                hit = self._look(self._row_texts(row, values))
                self._mention(row, hit.names)
                if hit.found:
                    self._add(PlaceKind.OTHER_STATE, [row], row.table, hit, identity=[row.path, row.table, row.row],
                              content=_sha256(repr(sorted(values.items()))))
        by_seq = {save.seq: save for save in self.saves.values()}
        for owner, row in side:
            save = self.saves.get(owner) or by_seq.get(owner)
            if save is not None:
                save.rows.append(row)
                save.title = save.title or titles.get(owner, "")
        files = self._intake_files(keys)
        for name, save in self.saves.items():
            self._save(str(name), save, files.get(name, []))

    def _intake_files(self, keys: Mapping[object, list[str]]) -> dict[object, list[str]]:
        """The files below the state folder that belong to each save."""
        state, found = self.cell.folders.state, {}
        for name, save in self.saves.items():
            kept = [f"{write_intake_pins.STORE_DIRNAME}/pending/{name}.json"]
            kept += [f"{write_intake_pins.STORE_DIRNAME}/{pin}{ending}" for pin in save.pins for ending in (".json", ".bin")]
            found[name] = [path for path in kept if (state / path).is_file()]
            for key in keys.get(name, ()):
                folder = state / reserved_paths.WRITE_INTAKE_INPUTS_DIRNAME / key
                if folder.is_dir():
                    found[name] += [f"{reserved_paths.WRITE_INTAKE_INPUTS_DIRNAME}/{key}/{below}"
                                    for below, entry in cell_remove_carry.walk(folder, None)
                                    if entry.is_file(follow_symlinks=False)]
            self.claimed.update(found[name])
        return found

    def _save(self, name: str, save: _Save, files: list[str]) -> None:
        texts, sums, same = [*save.texts, save.title], [], False
        for file in files:
            place, path = Place(Tree.STATE, file), self.cell.folders.state / file
            size, digest = path.stat().st_size, cell_remove_carry.sha256_of(path)
            sums.append(digest)
            if digest in self.sizes.get(size, ()):
                same = True
            elif (values := self._texts(place, path, size, False)) is None:
                self.unread[place] = None
            else:
                texts += [text for value in values for text in strings(value)]
        hit = self._look(texts)
        places = (save.place, *save.rows, *(Place(Tree.STATE, file) for file in files))
        for place in places:
            self._mention(place, hit.names)
        if hit.found or same:
            # A retry changes the rest of the row, and the save stays the same.
            self._add(
                PlaceKind.OTHER_STATE if save.open else PlaceKind.KEPT_SAVE, places, save.title or save.command, hit,
                identity=[name], content=_sha256(json.dumps([save.command, save.arguments, sorted(sums)], default=repr)),
                why=None if hit.found else Why.SAME_FILE, known_by=_day(save.accepted) if save.accepted else None,
                goes=() if save.open else places,
            )

    # ---------------------------------------------------------------------------------------- what goes beside the item

    def _voices(self) -> tuple[VoiceProfile, ...]:
        """Every voice profile, when an original of the item has a sound track."""
        files = {*self.ours, *(page.original for path in self.pages if (page := self.index.pages[path]).original)}
        if not any(media_types.media_type_for(path) in ("audio", "video") for path in files):  # nosemgrep: ep-word-membership -- media_types.KINDS
            return ()
        path = self.cell.folders.state / voice_profiles.FILENAME
        store = voice_profiles.load_store(path)
        if not store and path.is_file() and path.stat().st_size > len("{}\n"):
            self.unread[Place(Tree.STATE, voice_profiles.FILENAME)] = None
        return tuple(VoiceProfile(self.ids.of("voice", [name], _sha256(json.dumps(store[name], sort_keys=True))), name)
                     for name in sorted(store))

    def _earlier_restores(self) -> tuple[EarlierRestore, ...]:
        return tuple(
            EarlierRestore(self.ids.of("restore", [tree.name], day), tree.name, day)
            for tree in sorted(self.cell.root.parent.glob(_EARLIER_RESTORES)) for day in [_day(tree.stat().st_mtime)]
        )

    # -------------------------------------------------------------------------------------------------------------- lines

    def _lines(self) -> tuple[Line, ...]:
        """One line for each page with its history, and one for the places of a kind whose words one of them holds."""
        alone: dict[str, list[Occurrence]] = {}
        groups: dict[PlaceKind, list[list[Occurrence]]] = {}
        pages = {each.places[0].path: each.id for each in self.found.values() if each.kind is PlaceKind.PAGE}
        for each in self.found.values():
            if each.kind is PlaceKind.PAGE:
                alone.setdefault(each.id, []).insert(0, each)
            elif each.kind is PlaceKind.HISTORY and each.page in pages:
                alone.setdefault(pages[each.page], []).append(each)
            else:
                groups.setdefault(each.kind, []).append([each])
        for name, members in list(alone.items()):
            members[1:] = sorted(members[1:], key=lambda entry: entry.places)
            if vault.in_append_only_tree(members[0].places[0].path) is not None:
                groups.setdefault(PlaceKind.PAGE, []).append(alone.pop(name))
        lines = [self._line(members) for members in alone.values()]
        for units in groups.values():
            leaders: list[list[Occurrence]] = []
            # The places with the most phrases lead, so each other one meets the largest line that holds its words.
            for unit in sorted(units, key=lambda unit: (-_size(unit[0]), unit[0].id)):
                words_here = unit[0].found.phrases if unit[0].found and unit[0].why is Why.PHRASE else None
                leader = None if words_here is None else next(
                    (line for line in leaders if line[0].why is Why.PHRASE and line[0].found
                     and words_here <= line[0].found.phrases), None)
                if leader is None:
                    leaders.append(list(unit))
                else:
                    leader.extend(unit)
            lines += map(self._line, leaders)
        return tuple(sorted(lines, key=lambda line: (line.kind, line.shown.places, line.id)))

    def _line(self, members: list[Occurrence]) -> Line:
        name = members[0].id if len(members) == 1 else self.ids.group(each.id for each in members)
        return Line(name, members[0].kind, tuple(members))

    def _check_ids(self, lines: Iterable[Line], others: Iterable[tuple[str, Place]]) -> None:
        """Refuse two ids that the owner would write alike, because one answer would then reach two places."""
        named = [(line.id, line.shown.places[0]) for line in lines]
        named += [(each.id, each.places[0]) for line in lines for each in line.members]
        seen: dict[str, str] = {}
        for name, place in (*named, *others):
            if seen.setdefault(name[:SHORT_ID], name) != name:
                raise PlanRefused({Refusal.SAME_LINE_ID: [place]})


def _size(occurrence: Occurrence) -> int:
    return len(occurrence.found.phrases) if occurrence.found else 0


def _machine_lines(entry: str) -> Iterator[str]:
    """The strings of the JSON lines in a log entry, where an escape can hide a word."""
    for line in entry.splitlines() if "\\" in entry else ():
        if line.startswith("{"):
            yield from strings(line)


def _lines_with(text: str, found: Found) -> list[str]:
    """The lines of a text that hold a word of a passage. The words of the lines are the words of the text, in order."""
    lines, before = [], 0
    for line in text.splitlines():
        behind = before + len(words(line))
        if any(start < behind and before < end for start, end in found.spans):
            lines.append(line.strip())
        before = behind
    return lines


def _starts_as_text(head: bytes) -> bool:
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as error:
        # The cut can go through the last character.
        return len(head) - error.start < 4
    return True


class _Pieces:
    """A large text in pieces that share their ends. A phrase in a shared end is found twice and counts once."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def __iter__(self) -> Iterator[str]:
        with self._path.open(encoding="utf-8", errors="replace") as stream:
            before = ""
            while piece := stream.read(_PIECE):
                yield before + piece
                before = piece[-_SHARED:]
