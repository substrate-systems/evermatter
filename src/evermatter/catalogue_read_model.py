"""The catalogue read model: per generation, the catalogue state that recall reads, kept current by one follower.

OpenSpec serve-recall-from-a-catalogue-read-model (D1, D2, D9). A request used to read every row of the context
catalogue and decide each page again, although those inputs change only when something commits. This module keeps
that state once per vault, in immutable generations:

- the page table: one row per page ID, with the page's scope, navigation, raw-material and store-held flags;
- the entry table: the context catalogue's task entries, by path.

A generation names five values (`Generation`). A request reads them once, from its own pinned store snapshot and the
context catalogue (`pin`). When the newest published generation names the same five, the request reads that
generation for its whole life. Otherwise it serves from today's path, and status counts why (`FALLBACK_REASONS`).

One follower thread per vault reads the two catalogue journals, the store's audit log and the collection store's
transaction rows after each commit, and builds the next generation from the paths that moved alone. It publishes by
one reference swap, so a reader never takes a lock and never sees a partial generation. Every array is chunked
(`Chunked`), and a new generation shares each chunk that its changes did not touch. When a journal or the audit log
cannot vouch for a gap, or the store's canonical identity changes, the follower loads the whole state again in the
bulk scope.

`EVERMATTER_READ_MODEL` switches it: `off` (the default) keeps today's paths and starts nothing.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Set
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple

from rpds import HashTrieMap, HashTrieSet

from . import (
    catalogue_adjacency,
    catalogue_listing,
    catalogue_native,
    catalogue_statistics,
    change_journal,
)
from .governance.principal import owner_local_thread

log = logging.getLogger(__name__)

ENV = "EVERMATTER_READ_MODEL"
OFF = "off"
PYTHON = "python"
NATIVE = "native"
PARITY = "parity"
#: The switch's values, a closed set that the design fixes.
# nosemgrep: ep-word-set -- The switch values that the design fixes, a closed set.
MODES = (OFF, PYTHON, NATIVE, PARITY)

#: Why a request served from today's path: the cases that the design names, a closed set.
FILE_MODE = "file_mode"
GENERATION_MISMATCH = "generation_mismatch"
ENGINE_ERROR = "engine_error"
UNKEYED_LEG = "unkeyed_leg"
VAULT_CAP = "vault_cap"
EVICTED = "evicted"
TOMBSTONE_BOUND = "tombstone_bound"
# nosemgrep: ep-word-set -- The fallback reasons that the design fixes, a closed set.
FALLBACK_REASONS = (FILE_MODE, GENERATION_MISMATCH, ENGINE_ERROR, UNKEYED_LEG, VAULT_CAP, EVICTED, TOMBSTONE_BOUND)
#: `native` without the compiled core serves the Python read model. Status counts it apart from the fallbacks.
MODULE_MISSING = "module_missing"

#: Slots per chunk of every array. A commit copies the chunks its changed rows fall in, and the outer tuple.
CHUNK = 1024
#: The most audit rows and transaction rows that one wake reads by key; a longer gap loads in bulk.
ROWS_PER_WAKE = 4096
#: Rows that a bulk load reads between two yields to a request.
BULK_YIELD_EVERY = 2048
#: How many parity differences status keeps, newest last. A resource bound.
DIFFERENCES_KEPT = 64

#: Logical payload budgets. The capacity example in the catalogue read model runbook sizes the defaults.
MAX_BYTES_ENV = "EVERMATTER_READ_MODEL_MAX_BYTES"
PROCESS_MAX_BYTES_ENV = "EVERMATTER_READ_MODEL_PROCESS_MAX_BYTES"
DEFAULT_VAULT_BYTES = 1 << 30
DEFAULT_PROCESS_BYTES = 2 * DEFAULT_VAULT_BYTES
#: The fixed share of one page row and one task entry in the memory model, beside their path bytes.
PAGE_ROW_BYTES = 64
ENTRY_ROW_BYTES = 96

_HOLDER = "catalogue_read_model"
_MEMO = "catalogue_read_model.pinned"
_REVISIONS_MEMO = "catalogue_read_model.revisions"


def mode() -> str:
    """The switch's value; an unknown value reads as `off`, the value that changes nothing."""
    value = (os.environ.get(ENV) or OFF).strip().lower()
    if value in MODES:
        return value
    if value not in _WARNED:
        _WARNED.add(value)
        log.warning("invalid %s; using %s", ENV, OFF)
    return OFF


_WARNED: set[str] = set()


def _cap(name: str) -> int:
    default = DEFAULT_VAULT_BYTES if name == MAX_BYTES_ENV else DEFAULT_PROCESS_BYTES
    value = (os.environ.get(name) or "").strip()
    if not value:
        return default
    try:
        return max(0, int(value))
    except ValueError:
        log.warning("invalid %s; using the default of %s bytes", name, default)
        return default


class Chunked:
    """A persistent array by ID, held in chunks of `CHUNK` slots.

    `updated` returns a new array that shares every chunk it did not write, so a reader of the old array keeps
    all of it. An unset slot reads as None.
    """

    __slots__ = ("chunks", "length")

    def __init__(self, chunks: tuple[tuple[Any, ...], ...] = (), length: int = 0) -> None:
        self.chunks = chunks
        self.length = length

    @classmethod
    def of(cls, values: Iterable[Any]) -> Chunked:
        held = list(values)
        return cls(tuple(tuple(held[start:start + CHUNK]) for start in range(0, len(held), CHUNK)), len(held))

    def __len__(self) -> int:
        return self.length

    def get(self, index: int) -> Any:
        chunk, offset = divmod(index, CHUNK)
        if index < 0 or chunk >= len(self.chunks) or offset >= len(self.chunks[chunk]):
            return None
        return self.chunks[chunk][offset]

    def __iter__(self) -> Iterator[Any]:
        for chunk in self.chunks:
            yield from chunk

    def updated(self, values: Mapping[int, Any]) -> Chunked:
        if not values:
            return self
        length = max(self.length, max(values) + 1)
        chunks = list(self.chunks)
        chunks.extend(() for _ in range(len(chunks), -(-length // CHUNK)))
        written: dict[int, list[Any]] = {}
        for index, value in values.items():
            chunk, offset = divmod(index, CHUNK)
            slots = written.get(chunk)
            if slots is None:
                slots = written[chunk] = list(chunks[chunk])
            slots.extend(None for _ in range(len(slots), offset + 1))
            slots[offset] = value
        for chunk, slots in written.items():
            chunks[chunk] = tuple(slots)
        return Chunked(tuple(chunks), length)


@dataclass(frozen=True, slots=True)
class Generation:
    """The five values that name what a generation holds; a request reads them once from its pinned snapshots."""

    #: The store's canonical identity, `(store_id, instance_id)`: adopting a replica renews it.
    identity: tuple[str, str]
    #: The store audit point, which moves with each page commit.
    audit_point: int
    #: The lexical catalogue's change-journal position.
    lexical: change_journal.Position
    #: The context catalogue's change-journal position.
    context: change_journal.Position
    #: The newest transaction row of the collection store.
    txn: int


@dataclass(frozen=True, slots=True)
class PageRow:
    """One page ID's row. A tombstoned ID keeps its path, so the page revives that ID when it returns."""

    path: str
    live: bool
    in_kb: bool = False
    in_vault: bool = False
    navigation: bool = False
    raw_material: bool = False
    store_held: bool = False
    #: The sequence of the generation that last changed this row.
    changed: int = 0
    status: str | None = None


class _Regions(NamedTuple):
    ids: HashTrieMap = HashTrieMap()
    size: int = 0


@dataclass(frozen=True, slots=True)
class Model:
    """One published generation. Nothing in it is ever changed: the follower builds the next one beside it."""

    generation: Generation
    #: The count of generations published on this generation line.
    sequence: int
    #: The ID epoch: a compaction gives every live page a new ID in a new epoch.
    epoch: int
    #: Every path that holds an ID in this epoch, live or tombstoned.
    ids: HashTrieMap
    #: `PageRow` by page ID.
    pages: Chunked
    #: The task entries at each path, in entry-ID order (`context_catalogue.TaskEntry`).
    entries: HashTrieMap | catalogue_native.Entries
    tombstones: int
    #: The paths whose rows this generation changed against the one before it.
    changed: frozenset[str]
    #: The collections that commits since the generation before landed on.
    moved: frozenset[str]
    #: The memory model's count of this generation's bytes (D8): its rows and the path bytes they hold.
    row_bytes: int = 0
    #: The kept verdicts of each live key at this generation (`Verdicts`). The mapping is the one mutable part:
    #: requests that pin this generation add the verdicts they decide, and the follower carries them forward.
    verdicts: dict = field(default_factory=dict, compare=False)
    verdicts_lock: Any = field(default_factory=threading.Lock, compare=False, repr=False)
    id_epoch: object = field(default_factory=object, compare=False, repr=False)
    declarations: HashTrieMap = field(default_factory=HashTrieMap, repr=False)
    ownership_paths: _Regions = field(default_factory=_Regions, repr=False)
    corpus: catalogue_statistics.Corpus | catalogue_native.Corpus | None = field(default=None, repr=False)
    drops: Counter = field(default_factory=Counter, compare=False, repr=False)
    # A second publication can advance the derived rows alone while the index still needs the save.
    activation_change: tuple[int, frozenset[str]] | None = None
    listing: catalogue_listing.Cache = field(default_factory=catalogue_listing.Cache, compare=False, repr=False)
    links: catalogue_adjacency.Cache = field(default_factory=catalogue_adjacency.Cache, compare=False, repr=False)

    def base_sizes(self) -> dict[str, int]:
        sizes = {
            "rows": self.row_bytes, "ownership": self.ownership_paths.size,
            "declarations": 40 * len(self.declarations), "adjacency": self.links.bytes_used(),
        }
        if self.corpus is not None:
            sizes.update(self.corpus.bytes_by_structure())
        if isinstance(self.entries, catalogue_native.Entries):
            sizes["task_entries"] = self.entries.table.bytes_used()
        return sizes

    def bytes_by_structure(self) -> dict[str, int]:
        sizes = Counter(self.base_sizes())
        sizes["skills"] = self.listing.size()
        with self.verdicts_lock:
            for table in self.verdicts.values():
                sizes.update(table.bytes_by_structure())
        return dict(sizes)

    @property
    def bytes(self) -> int:
        return sum(self.bytes_by_structure().values())

    def page_id(self, path: str) -> int | None:
        """The page's ID while it is live in this generation, else None."""
        found = self.ids.get(path)
        return found if found is not None and self.pages.get(found).live else None

    def page(self, path: str) -> PageRow | None:
        found = self.page_id(path)
        return None if found is None else self.pages.get(found)

    def task_entries(self, path: str) -> tuple[Any, ...]:
        return self.entries.get(path, ())

    def live_pages(self) -> int:
        return len(self.ids) - self.tombstones

    def compaction_due(self) -> bool:
        """Tombstones have reached a quarter of the IDs: a bulk pass compacts them into a new epoch."""
        return self.tombstones > 0 and 4 * self.tombstones >= len(self.ids)

    def past_tombstone_bound(self) -> bool:
        """Tombstones have reached half of the IDs: the vault serves today's path until the compaction publishes."""
        return self.tombstones > 0 and 2 * self.tombstones >= len(self.ids)


class _Vault:
    """One vault's read model: the published generation, its follower and what status reports."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.key = _key(root)
        self.model: Model | None = None
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.idle = threading.Event()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.fallbacks: Counter[str] = Counter()
        self.module_missing = 0
        self.loading = False
        self.bulk_loads = 0
        self.bulk_load_seconds: float | None = None
        self.compactions = 0
        self.errors = 0
        self.differences: list[dict[str, Any]] = []
        self.difference_count = 0
        #: The process cap dropped this vault's read model; its next request reloads it in bulk.
        self.evicted = False
        self.drops = Counter()
        self.capped: tuple[Generation, int] | None = None
        self.charged = 0
        self.last_pinned = 0.0
        #: Verdicts that requests decided with today's predicates because no table kept them.
        self.decided = 0
        self.restricted_projections = 0

    def count(self, reason: str) -> None:
        with self.lock:
            self.fallbacks[reason] += 1

    def start(self) -> None:
        """Start the follower if it is not running, and wake it."""
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.stop.clear()
                # The follower reads every page as the owner: the read model is shared state that each request
                # cuts to its own caller's verdicts.
                self.thread = threading.Thread(
                    target=owner_local_thread(_follow), args=(self,), name="catalogue-read-model", daemon=True,
                )
                self.thread.start()
        self.wake.set()


_VAULTS: dict[Path, _Vault] = {}
_VAULTS_LOCK = threading.Lock()
_RESIDENT_BYTES = 0


def _key(vault_root: Path) -> Path:
    # The writer and a reader may spell the vault's path differently; one vault keeps one read model.
    return Path(vault_root).resolve()


def _vault(vault_root: Path, *, create: bool = True) -> _Vault | None:
    key = _key(vault_root)
    with _VAULTS_LOCK:
        found = _VAULTS.get(key)
        if found is None and create:
            found = _VAULTS[key] = _Vault(Path(vault_root))
        return found


# -- requests --------------------------------------------------------------- #


def pin(vault_root: Path) -> Model | None:
    """The generation that this request reads for its whole life, or None when today's path serves it.

    The request reads the five values once, from its store snapshot and the context catalogue, and keeps the
    answer in the snapshot's memo, so every lane of the request reads the same generation. None with the switch
    `off`, and for each fallback that the design names, which status counts by reason.
    """
    current = mode()
    if current == OFF:
        return None
    from . import find_corpus

    root = Path(vault_root)
    if not find_corpus.store_serves(root):
        _vault(root).count(FILE_MODE)
        return None
    from .vault_store import read as store_read

    with store_read.snapshot(root) as view:
        if _MEMO not in view.memo:
            view.memo[_MEMO] = _pinned(root, view, current)
        return view.memo[_MEMO]


def _pinned(root: Path, view: Any, current: str) -> Model | None:
    from . import context_catalogue

    vault = _vault(root)
    try:
        values = _store_values(view)
        context = context_catalogue.read_journal_position(root)
    except Exception:  # noqa: BLE001 - an unreadable position serves today's path, never a wrong generation.
        log.debug("catalogue read model: the request's position is unreadable", exc_info=True)
        vault.count(ENGINE_ERROR)
        return None
    model = vault.model
    cap = _cap(MAX_BYTES_ENV)
    if (model is None and vault.capped is not None and values is not None and context is not None
            and vault.capped == (_generation(values, context), cap)):
        vault.count(VAULT_CAP)
        return None
    if model is None and vault.evicted:
        vault.count(EVICTED)
        vault.start()
        return None
    if values is None or context is None or model is None or model.generation != _generation(values, context):
        vault.count(GENERATION_MISMATCH)
        vault.start()
        return None
    if vault.charged > cap:
        _recharge(vault, model)
        if vault.model is not model:
            vault.count(VAULT_CAP)
            return None
    if model.past_tombstone_bound():
        vault.count(TOMBSTONE_BOUND)
        vault.start()
        return None
    if current != PARITY:
        from . import lexstore

        lexstore.release_replaced_rows(vault.key, native=uses_native(model))
    with vault.lock:
        vault.last_pinned = time.monotonic()
        if current in (NATIVE, PARITY) and catalogue_native.companion() is None:
            vault.module_missing += 1
    return model


# -- admission keys (D3) ---------------------------------------------------------- #

class CutLeg(NamedTuple):
    """A page cut, the purpose that it releases for and the reader's own filter, which decides any page that the
    store does not hold: the leg of a reader that applies the cut itself (`egress.CutRelease` carries the same)."""

    cut: Any
    purpose: str | None
    keep: Any


#: The component of a leg that admits every page: the owner's `sees`, or a policy that excludes nothing.
ALL = ("all",)


def component(leg: Any) -> Any:
    """The key component of one admission leg, or None when no generation can name its inputs (D3's table).

    None admits every page. A cut release names its cut's released set by digest, never its revision, so an
    unchanged release keeps its key across commits. A leg that names its own component (the marker-owned
    release, the live access policy) answers for itself, and any other leg by its `Admission` identity.
    """
    if leg is None:
        return ALL
    from .governance import egress
    from .published_admission import admission_of

    if isinstance(leg, egress.CutRelease):
        leg = CutLeg(leg.cut.cut, leg.purpose, leg.keep)
    if isinstance(leg, CutLeg):
        inner = component(leg.keep)
        return None if inner is None else ("cut", leg.cut.digest, leg.purpose, inner)
    named = getattr(leg, "read_model_component", None)
    if callable(named):
        return named()
    admission = admission_of(leg)
    return None if admission is None else admission.identity()


def admission_key(vault_root: Path, legs: Iterable[Any]) -> tuple | None:
    """The admission key of a request's legs: one component per leg, and the registry and overlay revisions.

    None when a leg has no component: a blocked policy, an unresolved principal, an authorization session, a
    bound writer or an unavailable boundary. Such a request serves from today's path whole.
    """
    parts = []
    for leg in legs:
        part = component(leg)
        if part is None:
            return None
        parts.append(part)
    return (*parts, _revisions(vault_root))


def keyed(vault_root: Path, legs: Iterable[Any]) -> tuple[Model, tuple] | None:
    """The request's pinned generation and admission key, or None when today's path serves it.

    Status counts an unkeyed leg as its own fallback reason.
    """
    model = pin(vault_root)
    if model is None:
        return None
    key = admission_key(vault_root, legs)
    if key is None:
        _vault(vault_root).count(UNKEYED_LEG)
        return None
    from .collection_store.ownership import ReadModelBinding

    for part in key[:-1]:
        # A cut still uses the marker-owned leg for paths that its store does not hold.
        while isinstance(part, tuple) and len(part) == 4 and part[0] == "cut":
            part = part[-1]
        binding = part[-1] if isinstance(part, tuple) and part else None
        if isinstance(binding, ReadModelBinding) and not binding.matches(model.generation.identity, model.declarations):
            _vault(vault_root).count(GENERATION_MISMATCH)
            return None
    return model, key


def _revisions(vault_root: Path) -> tuple:
    """The registry and overlay revisions at the request's store snapshot, read once per request."""
    from .vault_store import read as store_read
    from .vault_store import rederive

    with store_read.snapshot(Path(vault_root)) as view:
        found = view.memo.get(_REVISIONS_MEMO)
        if found is None:
            found = view.memo[_REVISIONS_MEMO] = tuple(sorted(rederive.recorded_revisions(view.connection).items()))
        return found


# -- verdicts (D3) ------------------------------------------------------------ #

#: A page's state under one key: no kept verdict, admitted, refused.
UNDECIDED, ADMITTED, REFUSED = 0, 1, 2
#: The verdict classes (D3). A live verdict is never kept, so no table holds that class.
PAGE_LOCAL, COLLECTION_HELD, DEPENDENT, LIVE = 1, 2, 3, 4
#: The most keys whose verdicts one vault carries from one generation to the next; the least recently read goes
#: first. A resource bound.
KEYS_KEPT = 32


class Record(NamedTuple):
    """What a kept verdict read beside its key and its own page: collections, the whole vault, other paths."""

    collections: frozenset[str] = frozenset()
    whole_vault: bool = False
    paths: frozenset[str] = frozenset()

    def verdict_class(self) -> int:
        if self.paths:
            return DEPENDENT
        return COLLECTION_HELD if self.collections or self.whole_vault else PAGE_LOCAL

    def joined(self, other: Record) -> Record:
        return Record(self.collections | other.collections, self.whole_vault or other.whole_vault,
                      self.paths | other.paths)


_LOCAL = Record()


class _Ranked(NamedTuple):
    """The counts include these live IDs. They never decide admission on a later request."""

    counts: catalogue_statistics.Counts | catalogue_native.Counts
    live: frozenset[int]

    def update(self, model: Model, scope: str, *, remove=(), add=(), following=None):
        corpus = model.corpus
        if isinstance(self.counts, catalogue_native.Counts):
            return self.counts.advance(following if following is not None else corpus, remove, add)
        removed = (model.pages.get(i).path for i in remove)
        added = (model.pages.get(i).path for i in add)
        return self.counts.changed(remove=corpus.scoped(removed, scope), add=corpus.scoped(added, scope))


@dataclass(frozen=True, slots=True)
class _Selection:
    """The admitted IDs and IDs that still need a decision for a candidate source."""

    kept: HashTrieMap
    pending: HashTrieSet
    source: tuple[str, ...] | frozenset[str] | None = None
    identity: object = field(default_factory=object)
    # A key may serve several lanes. Only the scopes that asked for ranking maintain counts.
    counts: dict[str, _Ranked] = field(default_factory=dict, compare=False)
    bitmap: Any = field(default=None, compare=False)

    def resolved(self, model: Model, kept: HashTrieMap, pending: HashTrieSet) -> _Selection:
        if kept is self.kept:
            return replace(self, pending=pending)
        counts = {}
        bitmap = self.bitmap
        if bitmap is not None or self.counts:
            entered = {i for i in self.pending if i in kept}
            if bitmap is not None:
                bitmap = bitmap.patch([], list(entered))
            for scope, base in self.counts.copy().items():
                added = entered - base.live
                updated = base.update(model, scope, add=added) if added else base.counts
                counts[scope] = _Ranked(updated, base.live - entered)
        return _Selection(kept, pending, self.source, counts=counts, bitmap=bitmap)


class AdmittedSet(Set[str]):
    """A request's admitted IDs, with live verdicts applied only to this handle."""

    __slots__ = ("model", "admission_key", "_kept", "_table", "_selection", "_vault", "key", "bitmap")

    def __init__(
        self, model: Model, key: tuple, selection: _Selection, live: dict[int, Any], table: Verdicts, vault: _Vault,
    ) -> None:
        self._vault = vault
        self.model = model
        self.admission_key = key
        self._table = table
        self._selection = selection
        self._kept = selection.kept.update(live.items()) if live else selection.kept
        # A live page can change membership without moving the generation. The cache key holds no model or proof.
        self.key = (selection.identity, frozenset(live))
        self.bitmap = selection.bitmap
        if self.bitmap is not None and live:
            self.bitmap = self.bitmap.patch([], list(live))

    def links_at(self, view: Any) -> catalogue_adjacency.Cache | None:
        return self.model.links if view is not None and view.memo.get(_MEMO) is self.model else None

    def recharge(self) -> None:
        _recharge(self._vault, self.model)

    @classmethod
    def _from_iterable(cls, paths: Iterable[str]) -> frozenset[str]:
        return frozenset(paths)

    def __contains__(self, path: object) -> bool:
        return isinstance(path, str) and self.model.page_id(path) in self._kept

    def __iter__(self) -> Iterator[str]:
        for page_id in self._kept:
            yield self.model.pages.get(page_id).path

    def __len__(self) -> int:
        return len(self._kept)

    def page_ids(self) -> Iterable[int]:
        return self._kept.keys()

    def statistics(self, scope: str) -> Any:
        """Adjust the counts for this request's independently decided live pages."""
        corpus = self.model.corpus
        if corpus is None:
            return None
        counts = self._selection.counts
        live = self.key[1]
        base = counts.get(scope)
        if base is None:
            updated = corpus.admitted(self, scope)
        elif base.live != live:
            updated = base.update(self.model, scope, remove=base.live - live, add=live - base.live)
        else:
            return base.counts.statistics()
        # Concurrent requests can replace this hint. The figures and the IDs they include travel together.
        with self._table.lock:
            counts[scope] = _Ranked(updated, live)
        self.recharge()
        return updated.statistics()

    def entry(self, path: str) -> Any:
        entries = self._kept.get(self.model.page_id(path))
        # The previous by-path map took the last released entry in catalogue order.
        return entries[-1] if entries else None

    def retain_units(self, scope: str, postings: Any) -> None:
        # Legacy statistics hold only weak references. Evicting this key also frees its unit indexes.
        with self._table.lock:
            self._table.units[scope] = postings
        self.recharge()

    def sql_paths(self) -> str:
        """The sorted path list legacy unit SQL needs, shared at one admission outcome."""
        import json

        held = self._table.sql_paths
        if held is not None and held[0] == self.key:
            return held[1]
        encoded = json.dumps(sorted(self), ensure_ascii=False)
        with self._table.lock:
            self._table.sql_paths = self.key, encoded
            self._table.sql_bytes = len(encoded.encode())
        _recharge(self._vault, self.model)
        return encoded

    def task_entries(self) -> list[Any]:
        return sorted((entry for found in self._kept.values() for entry in found), key=lambda entry: entry.entry_id)


class ParityPaths(frozenset[str]):
    """Serve the original path set and carry its alternative only to the same request's ranking."""

    candidate: AdmittedSet

    def __new__(cls, original: Iterable[str], candidate: AdmittedSet):
        paths = super().__new__(cls, original)
        paths.candidate = candidate
        return paths


class ParityEntries(list):
    """The original task entries beside their read model, for the parity run alone."""

    def __init__(self, original: list, candidate: AdmittedSet) -> None:
        super().__init__(original)
        self.candidate = candidate


class ParityByPath(dict):
    """The graph owner serves these original targets and checks the alternative on the same pin."""

    def __init__(self, entries: ParityEntries):
        super().__init__((entry.path, entry) for entry in entries)
        self.candidate = entries.candidate


def entries_by_path(entries) -> Mapping[str, Any]:
    if isinstance(entries, AdmittedSet):
        return AdmittedEntries(entries)
    if isinstance(entries, ParityEntries):
        return ParityByPath(entries)
    return {entry.path: entry for entry in entries}


class AdmittedEntries(Mapping[str, Any]):
    """Entries by path for task links and cited recordings, built only when a consumer asks for one."""

    def __init__(self, admitted: AdmittedSet) -> None:
        self.admitted = admitted

    def __getitem__(self, path: str) -> Any:
        entry = self.admitted.entry(path)
        if entry is None:
            raise KeyError(path)
        return entry

    def __iter__(self) -> Iterator[str]:
        return iter(self.admitted)

    def __len__(self) -> int:
        return len(self.admitted)


_NO_IDS = HashTrieSet()


def _without_id(index: HashTrieMap, key: str, page_id: int) -> HashTrieMap:
    remaining = index.get(key, _NO_IDS).discard(page_id)
    return index.insert(key, remaining) if remaining else index.discard(key)


class Verdicts:
    """One key's kept verdicts at one generation, by page ID.

    `states` holds a page's state under a page leg's key (`UNDECIDED`, `ADMITTED` or `REFUSED`). An entry key keeps,
    by page ID, the verdict of each task entry at that page (`entries`). A verdict that is not page-local keeps its
    record (`records`), and three indexes find the pages that a commit re-decides without a walk: by collection, the
    pages whose records name the whole vault, and by named path.
    """

    __slots__ = ("lock", "states", "entries", "records", "by_collection", "whole_vault", "dependants", "used", "selection",
                 "sql_paths", "sql_bytes", "entry_count", "witness_count", "units")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        # A follower must drop only the affected IDs and share the other verdicts with pinned readers.
        self.states = HashTrieMap()
        self.entries = HashTrieMap()
        self.records = HashTrieMap()
        self.by_collection = HashTrieMap()
        self.whole_vault = HashTrieSet()
        self.dependants = HashTrieMap()
        self.used = time.monotonic()
        self.selection: _Selection | None = None
        self.sql_paths: tuple[tuple, str] | None = None
        self.sql_bytes = self.entry_count = self.witness_count = 0
        self.units: dict[str, Any] = {}

    def bytes_by_structure(self) -> Counter[str]:
        """Charge logical table rows and indexes. Shared catalogue rows stay with their generation."""
        with self.lock:
            sizes = Counter(
                verdicts=8 * (len(self.states) + len(self.entries) + self.entry_count),
                records=16 * len(self.records) + 8 * self.witness_count,
                sql_paths=self.sql_bytes,
                unit_postings=sum(postings.bytes_used() for postings in self.units.values()),
            )
            selection = self.selection
            if selection is not None:
                sizes["selection"] = 8 * (len(selection.pending) + len(selection.kept))
                if selection.bitmap is not None:
                    sizes["selection"] += selection.bitmap.bytes_used()
                if selection.source is not None:
                    sizes["selection"] += 8 * len(selection.source)
                for base in selection.counts.copy().values():
                    sizes["selection"] += 8 * len(base.live)
                    sizes.update(base.counts.bytes_by_structure())
            return sizes

    def kept(self, page_id: int) -> tuple[int, Record]:
        """The page's state and the record of its kept verdict."""
        with self.lock:
            state = self.states.get(page_id, UNDECIDED)
            return state, self.records.get(page_id, _LOCAL)

    def kept_entry(self, page_id: int, entry: Any) -> tuple[bool | None, Record]:
        with self.lock:
            found = self.entries.get(page_id)
            return (None if found is None else found.get(entry)), self.records.get(page_id, _LOCAL)

    def verdict_class(self, page_id: int) -> int:
        """The class of the page's kept verdict, or `LIVE` when none is kept."""
        with self.lock:
            decided = page_id in self.states or page_id in self.entries
            return self.records.get(page_id, _LOCAL).verdict_class() if decided else LIVE

    def keep(self, page_id: int, allowed: bool, record: Record) -> None:
        with self.lock:
            self.states = self.states.insert(page_id, ADMITTED if allowed else REFUSED)
            self._index(page_id, record)

    def keep_entry(self, page_id: int, entry: Any, allowed: bool, record: Record) -> None:
        with self.lock:
            previous = self.entries.get(page_id, {})
            self.entry_count += int(entry not in previous)
            self.entries = self.entries.insert(page_id, {**previous, entry: allowed})
            held = self.records.get(page_id)
            self._index(page_id, record if held is None else held.joined(record))

    def _index(self, page_id: int, record: Record) -> None:
        self._unindex(page_id)
        if record == _LOCAL:
            return
        self.witness_count += len(record.collections) + len(record.paths) + int(record.whole_vault)
        self.records = self.records.insert(page_id, record)
        for cid in record.collections:
            self.by_collection = self.by_collection.insert(cid, self.by_collection.get(cid, _NO_IDS).insert(page_id))
        if record.whole_vault:
            self.whole_vault = self.whole_vault.insert(page_id)
        for path in record.paths:
            self.dependants = self.dependants.insert(path, self.dependants.get(path, _NO_IDS).insert(page_id))

    def _unindex(self, page_id: int) -> None:
        record = self.records.get(page_id)
        if record is None:
            return
        self.witness_count -= len(record.collections) + len(record.paths) + int(record.whole_vault)
        self.records = self.records.discard(page_id)
        for cid in record.collections:
            self.by_collection = _without_id(self.by_collection, cid, page_id)
        self.whole_vault = self.whole_vault.discard(page_id)
        for path in record.paths:
            self.dependants = _without_id(self.dependants, path, page_id)

    def carried(
        self, model: Model, changed_ids: Iterable[int], changed: Iterable[str], moved: frozenset[str], corpus,
    ) -> Verdicts:
        """This table at the next generation: every verdict kept except those that the commit may change.

        It drops the changed pages, the pages whose verdicts read a changed path, the pages whose records name a
        collection that moved, and on any move the pages whose records name the whole vault. The next request
        that reads one of them decides it again.
        """
        with self.lock:
            dropped = set(changed_ids)
            for path in changed:
                dropped.update(self.dependants.get(path, _NO_IDS))
            for cid in moved:
                dropped.update(self.by_collection.get(cid, _NO_IDS))
            if moved:
                dropped.update(self.whole_vault)
            following = Verdicts()
            following.states, following.entries = self.states, self.entries
            following.records, following.by_collection = self.records, self.by_collection
            following.whole_vault, following.dependants = self.whole_vault, self.dependants
            following.used = self.used
            following.units = self.units.copy()
            following.entry_count, following.witness_count = self.entry_count, self.witness_count
            selection = self.selection
        for page_id in dropped:
            following.states = following.states.discard(page_id)
            following.entry_count -= len(following.entries.get(page_id, ()))
            following.entries = following.entries.discard(page_id)
            following._unindex(page_id)
        if selection is not None:
            kept, pending = selection.kept, selection.pending
            removed = {i for i in dropped if i in kept}
            for page_id in dropped:
                kept = kept.discard(page_id)
                pending = pending.insert(page_id)
            counts = selection.counts.copy()
            for scope, base in counts.items():
                affected = removed | (dropped & base.live)
                # Native selections bind to a snapshot. Even a wholly withheld edit advances that binding.
                if affected or isinstance(corpus, catalogue_native.Corpus):
                    updated = base.update(model, scope, remove=affected, following=corpus)
                    counts[scope] = _Ranked(updated, base.live - dropped)
            bitmap = selection.bitmap
            if bitmap is not None and removed:
                bitmap = bitmap.patch(list(removed), [])
            following.selection = _Selection(kept, pending, selection.source, counts=counts, bitmap=bitmap)
        return following


def _carried(model: Model, ids: HashTrieMap, changed: frozenset[str], moved: frozenset[str], corpus) -> dict:
    """The verdict tables of the generation after `model`, for its most recently read keys."""
    with model.verdicts_lock:
        tables = tuple(model.verdicts.items())
    changed_ids = [found for path in changed if (found := ids.get(path)) is not None]
    return {key: table.carried(model, changed_ids, changed, moved, corpus) for key, table in tables}


def _table(model: Model, key: tuple) -> Verdicts:
    """The key's table at this generation. A new key past `KEYS_KEPT` drops the least recently read table."""
    with model.verdicts_lock:
        table = model.verdicts.get(key)
        if table is None:
            if len(model.verdicts) >= KEYS_KEPT:
                oldest = min(model.verdicts, key=lambda found: model.verdicts[found].used)
                del model.verdicts[oldest]
                model.drops["key_count"] += 1
            table = model.verdicts[key] = Verdicts()
        table.used = time.monotonic()
        return table


class _Reading:
    """`sees` for `context_views._admits`: it decides each path through the key's table and notes what it read.

    A Planning anchor's row release (`plan_rows`) reads the collection store row by row, which no record names,
    so reading it makes the entry's verdict live.
    """

    __slots__ = ("_decider", "_leg", "reads", "live")

    def __init__(self, decider: _Decider, leg: Any) -> None:
        self._decider = decider
        self._leg = leg
        self.reads: list[tuple[str, Record | None]] = []
        self.live = False

    def __call__(self, path: str) -> bool:
        allowed, record = self._decider.verdict(self._leg, path)
        self.reads.append((path, record))
        return allowed

    @property
    def plan_rows(self) -> Any:
        rows = getattr(self._leg, "plan_rows", None)
        if rows is not None:
            self.live = True
        return rows

    def record(self, own: str) -> Record | None:
        """The entry verdict's record: what each verdict that it read names, and every path but its own page."""
        if self.live:
            return None
        joined = _LOCAL
        for path, found in self.reads:
            if found is None:
                return None
            joined = joined.joined(found)
            if path != own:
                joined = joined.joined(Record(paths=frozenset((path,))))
        return joined


class _Decider:
    """The verdicts of one request's legs at its pinned generation: kept ones read, the others decided by today's
    predicates and kept by class (D3). It runs on the request's thread, so a decision queues no governance work
    behind the collection store's turns."""

    def __init__(self, vault_root: Path, model: Model, revisions: tuple, records: Any) -> None:
        self.root = Path(vault_root)
        self.model = model
        self.revisions = revisions
        self.records = records
        self._components: dict[int, Any] = {}
        self.decided = 0

    def _component(self, leg: Any) -> Any:
        found = self._components.get(id(leg))
        if found is None:
            found = self._components[id(leg)] = (leg, component(leg))
        return found[1]

    def verdict(self, leg: Any, path: str) -> tuple[bool, Record | None]:
        """The leg's verdict on `path`, and its record, or None for a live verdict."""
        part = self._component(leg)
        if part == ALL:
            return True, _LOCAL
        page_id = self.model.page_id(path)
        if page_id is None or part is None:
            # No row names the page at this generation, or the leg has no key: today's decision, kept nowhere.
            return bool(leg(path)), None
        table = _table(self.model, ("leg", part, self.revisions))
        state, record = table.kept(page_id)
        if state != UNDECIDED:
            return state == ADMITTED, record
        self.decided += 1
        allowed, record = _decided(self.root, leg, path, self.model.pages.get(page_id), self.records)
        if record is not None:
            table.keep(page_id, allowed, record)
        return allowed, record

    def many(self, leg: Any, paths: Iterable[str]) -> dict[str, bool]:
        """The leg's verdict on each of `paths`: kept ones read, the others decided together by the leg's set rule
        (`Admission.decide_many`, as today's published plan decides) and kept by class."""
        part = self._component(leg)
        wanted = list(dict.fromkeys(paths))
        if part == ALL:
            return dict.fromkeys(wanted, True)
        if part is None:
            return {path: bool(leg(path)) for path in wanted}
        table = _table(self.model, ("leg", part, self.revisions))
        found: dict[str, bool] = {}
        undecided: dict[str, int | None] = {}
        for path in wanted:
            page_id = self.model.page_id(path)
            state = UNDECIDED if page_id is None else table.kept(page_id)[0]
            if state == UNDECIDED:
                undecided[path] = page_id
            else:
                found[path] = state == ADMITTED
        if undecided:
            self.decided += len(undecided)
            rows = {path: None if page_id is None else self.model.pages.get(page_id)
                    for path, page_id in undecided.items()}
            for path, (allowed, record) in _decided_many(self.root, leg, rows, self.records).items():
                found[path] = allowed
                if record is not None and (page_id := undecided[path]) is not None:
                    table.keep(page_id, allowed, record)
        return {path: found[path] for path in wanted}

    def settled(self, leg: Any, path: str) -> bool:
        """Whether deciding the leg on `path` asks the store nothing: its verdict is kept, or a cut decides it."""
        from .governance import egress

        part = self._component(leg)
        if part == ALL:
            return True
        page_id = self.model.page_id(path)
        if page_id is None or part is None:
            return False
        if _table(self.model, ("leg", part, self.revisions)).kept(page_id)[0] != UNDECIDED:
            return True
        cut = leg.cut.cut if isinstance(leg, egress.CutRelease) else leg.cut if isinstance(leg, CutLeg) else None
        return cut is not None and (path in cut.paths or self.model.pages.get(page_id).store_held)

    def entry(self, sees: Any, entry: Any) -> tuple[bool, Record | None]:
        """`context_views._admits(entry, sees)`, kept under the entry key of `sees`."""
        from . import context_views

        if sees is None:
            return True, _LOCAL
        part = self._component(sees)
        page_id = self.model.page_id(entry.path)
        if page_id is None or part is None:
            return context_views._admits(entry, sees), None
        table = _table(self.model, ("entries", part, self.revisions))
        allowed, record = table.kept_entry(page_id, entry)
        if allowed is not None:
            return allowed, record
        reading = _Reading(self, sees)
        allowed = context_views._admits(entry, reading)
        record = reading.record(entry.path)
        if record is not None:
            table.keep_entry(page_id, entry, allowed, record)
        return allowed, record


def _decided(root: Path, leg: Any, path: str, row: PageRow | None, records: Any) -> tuple[bool, Record | None]:
    """Today's verdict of `leg` on `path`, and the record that names what it read, or None when it is live.

    Each leg shape decides as its own call does (D3's table). A cut decides a page that the store holds by
    membership, at the generation whose audit point fixes the store's pages, so that verdict is page-local.
    """
    from .governance import egress
    from .published_admission import admission_of

    if leg is None:
        return True, _LOCAL
    if isinstance(leg, egress.CutRelease):
        leg = CutLeg(leg.cut.cut, leg.purpose, leg.keep)
    if isinstance(leg, CutLeg):
        if path in leg.cut.paths:
            return True, _LOCAL
        if row is not None and row.store_held:
            return False, _LOCAL
        return _decided(root, leg.keep, path, row, records)
    if isinstance(leg, egress.OwnedRelease):
        if leg.owned(path):
            return _decided(root, leg.keep, path, row, records)
        return _decided(root, leg.content_ok, path, row, records)
    if getattr(leg, "read_model_page_local", False):
        return bool(leg(path)), _LOCAL
    admission = admission_of(leg)
    if admission is None:
        return bool(leg(path)), None
    mark = records.mark(path)
    allowed, page_local = admission.decide(path, True)
    return allowed, _classified(root, path, page_local, row, records.since(path, mark))


def _decided_many(
    root: Path, leg: Any, rows: Mapping[str, PageRow | None], records: Any,
) -> dict[str, tuple[bool, Record | None]]:
    """`_decided` of each page of `rows`, with each admission's pages decided together by its set rule."""
    from .governance import egress
    from .published_admission import admission_of

    if leg is None:
        return dict.fromkeys(rows, (True, _LOCAL))
    if isinstance(leg, egress.CutRelease):
        leg = CutLeg(leg.cut.cut, leg.purpose, leg.keep)
    if isinstance(leg, CutLeg):
        found = {path: (True, _LOCAL) for path in rows if path in leg.cut.paths}
        found.update({path: (False, _LOCAL) for path, row in rows.items()
                      if path not in found and row is not None and row.store_held})
        rest = {path: row for path, row in rows.items() if path not in found}
        return {**found, **(_decided_many(root, leg.keep, rest, records) if rest else {})}
    if isinstance(leg, egress.OwnedRelease):
        owned = {path: row for path, row in rows.items() if leg.owned(path)}
        rest = {path: row for path, row in rows.items() if path not in owned}
        return {**(_decided_many(root, leg.keep, owned, records) if owned else {}),
                **(_decided_many(root, leg.content_ok, rest, records) if rest else {})}
    admission = admission_of(leg)
    if admission is None or getattr(leg, "read_model_page_local", False):
        return {path: _decided(root, leg, path, row, records) for path, row in rows.items()}
    marks = {path: records.mark(path) for path in rows}
    answers = admission.decide_many(list(rows), True)
    return {
        path: (allowed, _classified(root, path, page_local, rows[path], records.since(path, marks[path])))
        for path, (allowed, page_local) in answers.items()
    }


def _classified(root: Path, path: str, page_local: bool, row: PageRow | None, answers: list) -> Record | None:
    """The record that keeps one verdict by its class, or None when the verdict is live (D3).

    `answers` are the release records of the store answers that the decision consumed.
    """
    from .collection_store import connection
    from .governance import egress

    if answers:
        # The collection store decided the page: its release records say what the verdict read (class 2).
        if any(found is None for found in answers) or not egress.store_decision_is_whole(root, path):
            return None
        witness = connection._ReleaseContributors()
        for found in answers:
            witness.include(found)
        if witness.changes_without_a_txn() or not (witness.collections or witness.whole_vault):
            return None
        return Record(frozenset(witness.collections), witness.whole_vault)
    # Today's published plan keeps a page-local verdict only while its row holds the page's bytes: the store's
    # rows always do, and a file's row only while its stat matches, which no generation names.
    if page_local and row is not None and row.store_held:
        return _LOCAL
    return None


def task_entries(
    vault_root: Path, keyed_request: tuple[Model, tuple], legs: Any, checkpoint: Any,
) -> AdmittedSet:
    """Read the released task entries of the pinned generation, re-deciding only pending IDs."""
    from contextlib import nullcontext

    from . import request_budget
    from .collection_store import connection
    from .published_admission import deciding

    model, key = keyed_request
    slot = ("task", *key)
    table = _table(model, slot)
    selection = table.selection
    if selection is None:
        bitmap = catalogue_native.companion().Admission() if uses_native(model) else None
        selection = _Selection(HashTrieMap(), HashTrieSet(model.ids[path] for path in model.entries), bitmap=bitmap)
    if not selection.pending:
        vault = _vault(vault_root)
        if table.selection is not selection:
            with table.lock:
                table.selection = selection
            _recharge(vault, model)
        return AdmittedSet(model, slot, selection, {}, table, vault)

    kept, pending, live = selection.kept, HashTrieSet(), {}
    with connection.recording_releases(transaction=model.generation.txn) as records:
        decider = _Decider(vault_root, model, key[-1], records)
        candidates = []
        scanned = 0
        for page_id in selection.pending:
            page = model.pages.get(page_id)
            if not page.live:
                continue
            entries, record = [], _LOCAL
            for entry in model.task_entries(page.path):
                if scanned and not scanned % request_budget.CHECKPOINT_EVERY:
                    checkpoint("working_set.task_context_entries")
                scanned += 1
                allowed, read = decider.entry(legs.sees, entry)
                record = _joined(record, read)
                if allowed:
                    entries.append(entry)
            candidates.append((page_id, page.path, tuple(entries), record))
        undecided = [path for _, path, entries, _ in candidates if entries and not decider.settled(legs.page_visible, path)]
        with deciding(undecided) if legs.page_visible is not None else nullcontext():
            for position, (page_id, path, entries, record) in enumerate(candidates):
                if position and not position % request_budget.CHECKPOINT_EVERY:
                    checkpoint("working_set.task_context_entries")
                for leg in (legs.page_visible, legs.indexable) if entries else ():
                    allowed, read = decider.verdict(leg, path)
                    record = _joined(record, read)
                    if not allowed:
                        entries = ()
                        break
                if record is None:
                    pending = pending.insert(page_id)
                    if entries:
                        live[page_id] = entries
                else:
                    if entries:
                        kept = kept.insert(page_id, entries)
                    with table.lock:
                        table._index(page_id, record)
    selection = selection.resolved(model, kept, pending)
    with table.lock:
        table.selection = selection
    vault = _vault(vault_root)
    with vault.lock:
        vault.decided += decider.decided
    _recharge(vault, model)
    return AdmittedSet(model, slot, selection, live, table, vault)


def _joined(first: Record | None, second: Record | None) -> Record | None:
    return None if first is None or second is None else first.joined(second)


def admitted_handle(
    vault_root: Path, keyed_request: tuple[Model, tuple], leg: Any, scope: str,
    candidates: tuple[str, ...] | frozenset[str], projection_key: tuple,
    *, parents: Mapping[str, str | None] | None = None,
) -> AdmittedSet | None:
    """Admit the lexical recall projection without walking it again at this generation."""
    from .collection_store import connection
    from .published_admission import deciding

    model, key = keyed_request
    slot = ("recall", scope, projection_key, *key)
    table = _table(model, slot)
    selection = table.selection
    split = None
    if parents is not None and scope != "vault":
        from .kbdir import managed_splitter

        split = managed_splitter()
    if selection is None:
        ids = [model.page_id(path) for path in candidates if split is None or split(path) is not None]
        if None in ids:
            _vault(vault_root).count(GENERATION_MISMATCH)
            return None
        selection = _Selection(HashTrieMap(), HashTrieSet(ids), candidates)
    elif selection.source is not candidates or selection.pending:
        # Access and scope are in the key. Only journaled paths can enter or leave the projection.
        def candidate(page_id: int) -> bool:
            page = model.pages.get(page_id)
            if not page.live or (split is not None and split(page.path) is None):
                return False
            if isinstance(candidates, frozenset):
                return page.path in candidates
            index = bisect_left(candidates, page.path)
            return index < len(candidates) and candidates[index] == page.path

        selection = replace(selection, source=candidates, pending=HashTrieSet(i for i in selection.pending if candidate(i)))
    if not selection.pending:
        vault = _vault(vault_root)
        if table.selection is not selection:
            with table.lock:
                table.selection = selection
            _recharge(vault, model)
        return AdmittedSet(model, slot, selection, {}, table, vault)

    kept, pending, live = selection.kept, HashTrieSet(), {}
    with connection.recording_releases(transaction=model.generation.txn) as records:
        decider = _Decider(vault_root, model, key[-1], records)
        paths = {model.pages.get(page_id).path: page_id for page_id in selection.pending}
        with deciding(path for path in paths if not decider.settled(leg, path)):
            verdicts = decider.many(leg, paths)
        # Authorize a parent even outside the search scope. Its own admission never depends on its children.
        required = {} if parents is None else {
            path: parent for path, allowed in verdicts.items() if allowed and (parent := parents[path]) is not None
        }
        parent_verdicts = {}
        if required:
            wanted = set(required.values())
            with deciding(path for path in wanted if not decider.settled(leg, path)):
                parent_verdicts = decider.many(leg, wanted)
        part = decider._component(leg)
        leg_table = None if part == ALL else _table(model, ("leg", part, key[-1]))
        for path, allowed in verdicts.items():
            page_id = paths[path]
            state, record = (ADMITTED, _LOCAL) if leg_table is None else leg_table.kept(page_id)
            if (parent := required.get(path)) is not None:
                allowed = parent_verdicts[parent]
                if leg_table is not None:
                    parent_id = model.page_id(parent)
                    if parent_id is None or (kept_parent := leg_table.kept(parent_id))[0] == UNDECIDED:
                        state = UNDECIDED
                    else:
                        record = record.joined(kept_parent[1]).joined(Record(paths=frozenset((parent,))))
            if state == UNDECIDED:
                pending = pending.insert(page_id)
                if allowed:
                    live[page_id] = True
            else:
                if allowed:
                    kept = kept.insert(page_id, True)
                with table.lock:
                    table._index(page_id, record)
    selection = selection.resolved(model, kept, pending)
    with table.lock:
        table.selection = selection
    vault = _vault(vault_root)
    with vault.lock:
        vault.decided += decider.decided
    _recharge(vault, model)
    return AdmittedSet(model, slot, selection, live, table, vault)


def uses_native(model: Model) -> bool:
    return isinstance(model.corpus, catalogue_native.Corpus)


def note_engine_error(vault_root: Path) -> None:
    log.debug("catalogue read model: retrying the original ranking", exc_info=True)
    _vault(vault_root).count(ENGINE_ERROR)


def note_restricted_projection(vault_root: Path) -> None:
    vault = _vault(vault_root)
    with vault.lock:
        vault.restricted_projections += 1


def admitted(
    vault_root: Path, keyed_request: tuple[Model, tuple], leg: Any, candidates: Iterable[str],
    live: Set[str] = frozenset(),
) -> set[str]:
    """The `candidates` that `leg` admits at the request's pinned generation: the published plan's storage (D3).

    The key's table answers each verdict that it keeps. The leg's set rule decides the rest on one store request,
    and each verdict is kept by its class. A page in `live` is newer than its catalogue row, so its predicate
    decides it and no table keeps that verdict.
    """
    from .collection_store import connection
    from .published_admission import deciding

    model, key = keyed_request
    wanted, pending = [], []
    for path in dict.fromkeys(candidates):
        (pending if path in live else wanted).append(path)
    with connection.recording_releases(transaction=model.generation.txn) as records:
        decider = _Decider(vault_root, model, key[-1], records)
        undecided = [path for path in wanted if not decider.settled(leg, path)]
        with deciding([*undecided, *pending]):
            found = {path for path, allowed in decider.many(leg, wanted).items() if allowed}
            found.update(path for path in pending if leg(path))
    vault = _vault(vault_root)
    with vault.lock:
        vault.decided += decider.decided
    if decider.decided:
        _recharge(vault, model)
    return found


def compare_paths(vault_root: Path, lane: str, model: Model, served: Set[str], today: Set[str]) -> None:
    """Under `parity`, record each page that the read model and today's path disagree on, by page ID alone."""
    if served == today:
        return
    pairs = [(model.page_id(path), "read_model") for path in served - today]
    pairs += [(model.page_id(path), "today") for path in today - served]
    record_difference(vault_root, lane, sorted(pairs, key=repr))


def activation_delta(
    vault_root: Path, lineage: tuple[str, str], point: int, view: Any,
) -> tuple[int, frozenset[str]] | None:
    """Reuse the follower's path set only when it bridges both ends of this listing update."""
    if mode() == OFF:
        return None
    vault = _vault(vault_root, create=False)
    model = vault.model if vault is not None else None
    if model is None or model.activation_change is None or model.generation.identity != lineage:
        return None
    previous, paths = model.activation_change
    if previous != point or model.generation.audit_point != view.audit_point():
        return None
    return model.generation.audit_point, paths


def wake(vault_root: Path) -> None:
    """Tell the vault's follower that something committed. Nothing happens with the switch `off`."""
    if mode() != OFF:
        _vault(vault_root).start()


def record_difference(vault_root: Path, lane: str, pairs: Iterable[tuple[Any, Any]]) -> None:
    """Record one parity difference: the lane and the differing pairs, never page text."""
    vault = _vault(vault_root)
    with vault.lock:
        vault.difference_count += 1
        vault.differences.append({"lane": lane, "pairs": [list(pair) for pair in pairs]})
        del vault.differences[:-DIFFERENCES_KEPT]


def compare_links(vault_root, targets, read, unread, marks):
    """Compare visible edges before ranking. Only the original read contributes caller diagnostics."""
    from itertools import zip_longest

    candidate = targets.candidate
    alternative_unread = None if unread is None else unread.copy()
    alternative_marks = None if marks is None else marks.copy()
    neighbors = read(targets, unread, marks)
    try:
        alternative = read(AdmittedEntries(candidate), alternative_unread, alternative_marks)
    except Exception:  # noqa: BLE001 - a parity failure cannot replace the original answer.
        record_difference(vault_root, "links", [("read_model", "error")])
        return neighbors
    page_id = candidate.model.page_id
    proposed = (item for item in alternative if item.other_rel in candidate)
    original = (item for item in neighbors if item.other_rel in targets)
    pairs = [
        (page_id(a.other_rel) if a else None, page_id(b.other_rel) if b else None)
        for a, b in zip_longest(proposed, original) if a != b
    ]
    for actual, expected in ((alternative_unread, unread), (alternative_marks, marks)):
        if actual != expected:
            pairs.extend((page_id(path), None) for path in actual - expected)
            pairs.extend((None, page_id(path)) for path in expected - actual)
    if pairs:
        record_difference(vault_root, "links", pairs)
    return neighbors


def compare_ranked(
    vault_root: Path, model: Model, served: list[tuple[str, float]], today: list[tuple[str, float]],
) -> None:
    """Compare every rank and its score at the same pin. Keep only the page IDs of differing pairs."""
    import math
    from itertools import zip_longest

    pairs = []
    for proposed, original in zip_longest(served, today):
        if proposed and original and proposed[0] == original[0] and math.isclose(proposed[1], original[1], rel_tol=1e-9):
            continue
        pairs.append((model.page_id(proposed[0]) if proposed else None, model.page_id(original[0]) if original else None))
    if pairs:
        record_difference(vault_root, "admitted_rank", pairs)


def compare(vault_root: Path, lane: str, candidate: AdmittedSet, today: Iterable[Any]) -> None:
    """Compare full task entries in order. A catalogue entry ID can be a private path."""
    from itertools import zip_longest

    def reference(entry: Any) -> int | None:
        return None if entry is None else candidate.model.page_id(entry.path)

    pairs = [
        (reference(served), reference(original))
        for served, original in zip_longest(candidate.task_entries(), today) if served != original
    ]
    if pairs:
        record_difference(vault_root, lane, pairs)


def status(vault_root: Path | None = None) -> dict[str, Any]:
    """What the read model holds and how it served: one vault's, or every vault's in this process.

    It reads counters alone, so a status call loads nothing.
    """
    def core(vault):
        model = vault.model if vault is not None else None
        return model is not None and uses_native(model)

    if vault_root is not None:
        found = _vault(vault_root, create=False)
        return {"mode": mode(), "core": "loaded" if core(found) else "absent",
                **(_vault_status(found) if found is not None else {})}
    with _VAULTS_LOCK:
        vaults = list(_VAULTS.values())
    return {"mode": mode(), "core": "loaded" if any(map(core, vaults)) else "absent",
            "vaults": [_vault_status(vault) for vault in vaults]}


def _vault_status(vault: _Vault) -> dict[str, Any]:
    from . import vocabulary_delta

    model = vault.model
    with vault.lock:
        counters = {
            "fallbacks": dict(vault.fallbacks),
            MODULE_MISSING: vault.module_missing,
            "loading": vault.loading,
            "bulk_loads": vault.bulk_loads,
            "bulk_load_seconds": vault.bulk_load_seconds,
            "compactions": vault.compactions,
            "evictions": vault.drops["process_cap"] + vault.drops[VAULT_CAP],
            "errors": vault.errors,
            "parity_differences": vault.difference_count,
            "verdicts_decided": vault.decided,
            "restricted_projections": vault.restricted_projections,
            "vocabulary_additions": vocabulary_delta.status(vault.root),
        }
    counters["key_evictions"] = vault.drops["key_count"] + vault.drops["key_bytes"]
    counters["evictions_by_reason"] = dict(vault.drops)
    counters["vault_limit_bytes"] = _cap(MAX_BYTES_ENV)
    counters["process_limit_bytes"] = _cap(PROCESS_MAX_BYTES_ENV)
    if model is None:
        return {"generation": None, "engine": None, **counters}
    sizes = model.bytes_by_structure()
    return {
        "generation": model.sequence,
        "engine": NATIVE if uses_native(model) else PYTHON,
        "epoch": model.epoch,
        "pages": model.live_pages(),
        "ids": len(model.ids),
        "tombstones": model.tombstones,
        "bytes": sum(sizes.values()),
        "bytes_by_structure": sizes,
        "skills_listing": model.listing.status(),
        "keys": len(model.verdicts),
        **counters,
    }


def settle(vault_root: Path, timeout: float = 30.0) -> bool:
    """Wake the follower and wait until it has caught up with what this thread can see. For tests and drills."""
    vault = _vault(vault_root)
    vault.idle.clear()
    vault.start()
    return vault.idle.wait(timeout)


def reset() -> None:
    """Stop every follower and drop every read model."""
    global _RESIDENT_BYTES
    with _VAULTS_LOCK:
        vaults = list(_VAULTS.values())
        _VAULTS.clear()
        _RESIDENT_BYTES = 0
    for vault in vaults:
        vault.stop.set()
        vault.wake.set()
    for vault in vaults:
        if vault.thread is not None and vault.thread is not threading.current_thread():
            vault.thread.join(timeout=10)


# -- the follower ------------------------------------------------------------ #


def _follow(vault: _Vault) -> None:
    while True:
        vault.wake.wait()
        vault.wake.clear()
        if vault.stop.is_set():
            return
        try:
            # Outside the bulk scope: a wake reads the rows that moved, which is a request's share of work.
            _advance(vault)
        except Exception:  # noqa: BLE001 - the follower must outlive a failed wake; requests serve today's path.
            log.warning("catalogue read model: a follower wake failed", exc_info=True)
            with vault.lock:
                vault.errors += 1
        if not vault.wake.is_set():
            vault.idle.set()


def _store_values(view: Any) -> tuple[tuple[str, str], int, change_journal.Position, int] | None:
    """The store side of a generation at `view`'s snapshot, or None when its lexical journal cannot vouch."""
    from . import lexstore
    from .collection_store import connection
    from .collection_store.views import store_identity

    conn = view.connection
    lexical = lexstore._journal_position(conn)
    if lexical is None:
        return None
    identity = store_identity(conn)
    return (identity["store_id"], identity["instance_id"]), view.audit_point(), lexical, connection.pin_commit(conn)


def _generation(
    values: tuple[tuple[str, str], int, change_journal.Position, int], context: change_journal.Position,
) -> Generation:
    identity, audit_point, lexical, txn = values
    return Generation(identity, audit_point, lexical, context, txn)


def _advance(vault: _Vault) -> None:
    """Publish the generation that the store and the context catalogue hold now."""
    from . import context_catalogue
    from .collection_store import ownership
    from .vault_store import read as store_read

    with store_read.snapshot(vault.root, join_request=False, holder=_HOLDER) as view:
        values = _store_values(view)
        model = vault.model
        if values is None:
            return
        identity, audit_point, lexical, txn = values
        use_native = _native_available(view.connection)
        if model is None or model.generation.identity != identity or (
            model.corpus is not None and isinstance(model.corpus, catalogue_native.Corpus) != use_native
        ):
            _bulk_load(vault, view, values)
            return
        rows = context_catalogue.read_task_rows(vault.root, model.generation.context)
        if rows is None or rows.position is None:
            return
        now = Generation(identity, audit_point, lexical, rows.position, txn)
        if now == model.generation:
            if model.compaction_due():
                _compact(vault, model, view)
            return
        delta = _delta(view, model, now, rows)
        if delta is None:
            _bulk_load(vault, view, values)
            return
        changed, moved, audited = delta
        lexical_rows = _lexical_rows(view.connection, changed)
        held = _store_held(view.connection, changed)
        entries = model.entries
        if rows.changed and isinstance(entries, catalogue_native.Entries):
            entries = entries.patched(_grouped(rows.rows), rows.changed)
        elif rows.changed:
            for path in rows.changed:
                entries = entries.discard(path)
            for path, found in _grouped(rows.rows).items():
                entries = entries.insert(path, found)
        revisions = {row[0]: row for row in ownership.declaration_revisions(view.connection, moved)} if moved else {}
        following = _patched(vault.root, model, now, changed, moved, lexical_rows, held, entries, revisions, view, audited)
        _publish(vault, following)
        if vault.model is not None and vault.model.compaction_due():
            _compact(vault, vault.model, view)
    if vault.model is not None and mode() != OFF and (
        model.generation.audit_point != now.audit_point or model.generation.lexical != now.lexical
    ):
        # Schedule after closing the follower's snapshot. A newer commit makes the consumer use its own log.
        from . import working_set_runtime

        working_set_runtime.refresh_after_publication(vault.root)


def _delta(
    view: Any, model: Model, now: Generation, rows: Any,
) -> tuple[frozenset[str], frozenset[str], frozenset[str]] | None:
    """The paths and collections that moved between `model` and `now`, or None when a source cannot vouch."""
    from . import lexstore
    from .collection_store import connection

    conn = view.connection
    lexical = lexstore._changed_paths(conn, model.generation.lexical, now.lexical)
    audited = view.pages_changed_since(model.generation.audit_point, rows=ROWS_PER_WAKE)
    committed = connection.collections_committed_after(conn, model.generation.txn, rows=ROWS_PER_WAKE)
    if lexical is None or audited is None or audited[0] != now.audit_point or committed is None or rows.changed is None:
        return None
    if committed[0] != now.txn:
        return None
    return frozenset(path for path in (*lexical, *audited[1], *rows.changed) if path), committed[1], audited[1]


def _patched(
    root: Path, model: Model, now: Generation, changed: frozenset[str], moved: frozenset[str],
    lexical: Mapping[str, tuple[bool, bool, bool, str | None]], held: set[str], entries: HashTrieMap | catalogue_native.Entries,
    revisions: Mapping[str, tuple], view: Any, audited: frozenset[str],
) -> Model:
    """The next generation: `model` with the rows of `changed` read again, sharing every untouched chunk."""
    sequence = model.sequence + 1
    ids, tombstones, rows = model.ids, model.tombstones, {}
    declarations, affected = _ownership_delta(root, model, moved, revisions)
    ownership_paths = model.ownership_paths
    next_id = len(model.pages)
    size = model.row_bytes
    if not isinstance(entries, catalogue_native.Entries):
        size += ENTRY_ROW_BYTES * sum(
            len(entries.get(path, ())) - len(model.entries.get(path, ())) for path in changed
        )
    for path in sorted(changed):
        found = ids.get(path)
        before = None if found is None else model.pages.get(found)
        row = _row(path, lexical.get(path), path in held, path in entries, sequence)
        if row is None:
            if before is not None and before.live:
                rows[found] = PageRow(path, False, changed=sequence)
                ownership_paths = _index_ownership_path(root, ownership_paths, path, found, keep=False)
                tombstones += 1
            continue
        if found is None:
            found, next_id = next_id, next_id + 1
            ids = ids.insert(path, found)
            size += _row_bytes(path)
        elif not before.live:
            tombstones -= 1
        if before is None or not before.live:
            ownership_paths = _index_ownership_path(root, ownership_paths, path, found, keep=True)
        rows[found] = row
    corpus = model.corpus
    if isinstance(corpus, catalogue_native.Corpus):
        corpus = corpus.patched(view.connection, ids, changed)
    elif corpus is not None:
        corpus = corpus.patched(view.connection, changed)
    return Model(
        now, sequence, model.epoch, ids, model.pages.updated(rows), entries, tombstones, changed, moved, size,
        _carried(model, ids, changed | affected, moved, corpus), id_epoch=model.id_epoch, corpus=corpus,
        declarations=declarations, ownership_paths=ownership_paths,
        listing=model.listing.carried(changed | affected, moved), drops=model.drops,
        activation_change=(model.generation.audit_point, audited)
        if now.audit_point != model.generation.audit_point else model.activation_change,
    )


def _index_ownership_path(root: Path, index: _Regions, path: str, page_id: int, *, keep: bool) -> _Regions:
    from . import structured_collections
    from .collection_store import ownership

    if not ownership.relevant(path):
        return index
    reference = structured_collections._reference_key(root, path)
    if reference is None:
        return index
    key = structured_collections._portable_path_key(reference)
    ids, size = index
    # Assignment can change at an exact path, a subtree or a log item boundary.
    for prefix in (key, *(key[:offset + 1] for offset, separator in enumerate(key) if separator in "/#")):
        current = ids.get(prefix, _NO_IDS)
        if keep != (page_id in current):
            if keep:
                size += 8 + (0 if current else len(prefix.encode()))
                ids = ids.insert(prefix, current.insert(page_id))
            else:
                size -= 8 + (len(prefix.encode()) if len(current) == 1 else 0)
                ids = _without_id(ids, prefix, page_id)
    return _Regions(ids, size)


def _ownership_index(root: Path, paths: Iterable[str]) -> _Regions:
    from . import foreground_priority

    index = _Regions()
    for page_id, path in enumerate(paths):
        if page_id and not page_id % BULK_YIELD_EVERY:
            foreground_priority.yield_in_bulk()
        index = _index_ownership_path(root, index, path, page_id, keep=True)
    return index


def _ownership_delta(
    root: Path, model: Model, moved: frozenset[str], revisions: Mapping[str, tuple],
) -> tuple[HashTrieMap, frozenset[str]]:
    from . import structured_collections
    from .collection_store import authority

    declarations = model.declarations
    affected = set()
    for cid in moved:
        before, after = declarations.get(cid), revisions.get(cid)
        if before == after:
            continue
        for row in (before, after):
            if row is None:
                continue
            _, manifest, source, layout, _ = row
            regions = authority._region_keys(manifest, source, layout)
            exact, subtrees, log_prefix = regions
            ids = set()
            for key in (*exact, *subtrees):
                ids.update(model.ownership_paths.ids.get(key, _NO_IDS))
            if log_prefix is not None:
                for page_id in model.ownership_paths.ids.get(log_prefix, _NO_IDS):
                    path = model.pages.get(page_id).path
                    reference = structured_collections._reference_key(root, path)
                    if reference is not None and authority._owns_key(
                        regions, structured_collections._portable_path_key(reference),
                    ):
                        ids.add(page_id)
            affected.update(model.pages.get(page_id).path for page_id in ids)
        declarations = declarations.discard(cid) if after is None else declarations.insert(cid, after)
    return declarations, frozenset(affected)


def _row_bytes(path: str) -> int:
    return PAGE_ROW_BYTES + len(path.encode())


def _bytes(paths: Iterable[str], entries: Mapping[str, tuple[Any, ...]]) -> int:
    """The memory model's bytes of a generation with these IDs and entries (D8)."""
    size = sum(_row_bytes(path) for path in paths)
    if not isinstance(entries, catalogue_native.Entries):
        size += ENTRY_ROW_BYTES * sum(len(found) for found in entries.values())
    return size


def _publish(vault: _Vault, model: Model) -> None:
    """Charge the tables before publication and evict keys before the vault."""
    with _VAULTS_LOCK:
        if _VAULTS.get(vault.key) is vault:
            _charge(vault, model)


def _recharge(vault: _Vault, model: Model) -> None:
    """A pinned reader can add a key after the follower has already replaced this generation."""
    with _VAULTS_LOCK:
        if vault.model is model and _VAULTS.get(vault.key) is vault:
            _charge(vault, model)


def _charge(vault: _Vault, model: Model) -> None:
    """Account for a published generation while holding the process lock."""
    global _RESIDENT_BYTES
    cap = _cap(MAX_BYTES_ENV)
    size = sum(model.base_sizes().values())
    if size > cap:
        vault.drops[VAULT_CAP] += 1
        _RESIDENT_BYTES -= vault.charged
        vault.capped = (model.generation, cap)
        vault.evicted = False
        vault.model = None
        vault.charged = 0
        return
    listing_size = model.listing.size()
    if size + listing_size > cap:
        model.listing.forget()
    else:
        size += listing_size
    with model.verdicts_lock:
        charges = {key: sum(table.bytes_by_structure().values()) for key, table in model.verdicts.items()}
        size += sum(charges.values())
        while size > cap and model.verdicts:
            oldest = min(model.verdicts, key=lambda key: model.verdicts[key].used)
            size -= charges[oldest]
            del model.verdicts[oldest]
            vault.drops["key_bytes"] += 1
    _RESIDENT_BYTES += size - vault.charged
    if vault.model is None:
        vault.last_pinned = time.monotonic()
    vault.charged = size
    vault.evicted = False
    vault.capped = None
    vault.model = model
    process = _cap(PROCESS_MAX_BYTES_ENV)
    if _RESIDENT_BYTES <= process:
        return
    # Another follower must not evict a model between reading its size and charging the new one.
    held = [found for found in _VAULTS.values() if found.model is not None]
    for found in sorted(held, key=lambda other: other.last_pinned):
        _RESIDENT_BYTES -= found.charged
        found.charged = 0
        found.evicted = True
        found.model = None
        found.drops["process_cap"] += 1
        if _RESIDENT_BYTES <= process:
            break


def _row(
    path: str, lexical: tuple[bool, bool, bool, str | None] | None, held: bool, has_entries: bool, sequence: int,
) -> PageRow | None:
    """A live page's row, or None when no catalogue and no store page names the path any more."""
    from .working_set_runtime import _is_raw_material

    if lexical is None and not held and not has_entries:
        return None
    in_kb, in_vault, navigation, status = lexical if lexical is not None else (False, False, False, None)
    return PageRow(path, True, in_kb, in_vault, navigation, _is_raw_material(path), held, sequence, status)


def _grouped(rows: Iterable[Any]) -> dict[str, tuple[Any, ...]]:
    """Task entries by path, in the entry-ID order that the catalogue read gives them. An entry with no path is no
    page's, and no request offers it."""
    grouped: dict[str, list[Any]] = {}
    for entry in rows:
        if entry.path:
            grouped.setdefault(entry.path, []).append(entry)
    return {path: tuple(found) for path, found in grouped.items()}


def _lexical_rows(conn: Any, paths: Iterable[str] | None) -> dict[str, tuple[bool, bool, bool, str | None]]:
    """`(in_kb, in_vault, navigation, status)` of the lexical catalogue's page rows: every row, or those of `paths`."""
    import json

    from . import foreground_priority, lexstore

    source = lexstore.lexical_source(conn, "pages")
    if paths is None:
        found = conn.execute(f"SELECT path, in_kb, in_vault, is_nav, status FROM {source}")
    else:
        found = conn.execute(
            f"SELECT path, in_kb, in_vault, is_nav, status FROM {source} WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(paths)),),
        )
    rows: dict[str, tuple[bool, bool, bool, str | None]] = {}
    for position, (path, in_kb, in_vault, navigation, status) in enumerate(found):
        if position and not position % BULK_YIELD_EVERY:
            foreground_priority.yield_in_bulk()
        rows[path] = (bool(in_kb), bool(in_vault), bool(navigation), status)
    return rows


def _store_held(conn: Any, paths: Iterable[str] | None) -> set[str]:
    """The paths that the store holds a page at: every one, or those of `paths`."""
    import json

    from .governance import trusted_views

    source = trusted_views.source(conn, "store_pages_meta")
    if paths is None:
        return {path for (path,) in conn.execute(f"SELECT path FROM {source}")}
    return {path for (path,) in conn.execute(
        f"SELECT path FROM {source} WHERE path IN (SELECT value FROM json_each(?))", (json.dumps(sorted(paths)),),
    )}


def _native_available(conn) -> bool:
    # A store awaiting full-text derivation has no postings to load, even with the extension installed.
    return mode() in (NATIVE, PARITY) and catalogue_native.companion() is not None and conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name IN ('fts', 'title_fts')"
    ).fetchone()[0] == 2


def _bulk_load(vault: _Vault, view: Any, values: tuple[tuple[str, str], int, change_journal.Position, int]) -> None:
    """Load the whole state at `view`'s snapshot in the bulk scope, and publish it as a new generation line.

    The load reads one pinned snapshot of each catalogue: the store's for the lexical rows and the store's pages,
    and one read transaction of the context catalogue. Requests serve from today's path until it publishes.
    """
    from . import context_catalogue, foreground_priority
    from .collection_store import ownership

    started = time.monotonic()
    with vault.lock:
        vault.loading = True
    try:
        with foreground_priority.bulk():
            # Before the whole-store reads: without task rows no generation can publish, and the next wake retries.
            rows = context_catalogue.read_task_rows(vault.root)
            if rows is None or rows.position is None:
                return
            lexical = _lexical_rows(view.connection, None)
            foreground_priority.yield_in_bulk()
            held = _store_held(view.connection, None)
            entries = _grouped(rows.rows)
            paths = sorted({*lexical, *held, *entries})
            declarations = HashTrieMap((row[0], row) for row in ownership.declaration_revisions(view.connection))
            ownership_paths = _ownership_index(vault.root, paths)
            before = vault.model
            epoch = 0 if before is None else before.epoch + 1
            pages = Chunked.of(_row(path, lexical.get(path), path in held, path in entries, 1) for path in paths)
            ids = HashTrieMap({path: index for index, path in enumerate(paths)})
            if _native_available(view.connection):
                corpus = catalogue_native.Corpus.load(view.connection, ids)
                table = catalogue_native.Entries(catalogue_native.companion().Entries()).patched(entries, entries)
            else:
                corpus = catalogue_statistics.Corpus.load(view.connection)
                table = HashTrieMap(entries)
            _publish(vault, Model(
                _generation(values, rows.position), 1, epoch, ids, pages,
                table, 0, frozenset(paths), frozenset(), _bytes(paths, table),
                declarations=declarations, ownership_paths=ownership_paths,
                corpus=corpus, drops=vault.drops,
            ))
    finally:
        with vault.lock:
            vault.loading = False
            vault.bulk_loads += 1
            vault.bulk_load_seconds = round(time.monotonic() - started, 3)


def _compact(vault: _Vault, model: Model, view: Any) -> None:
    """Give every live page a new ID in a new epoch, dropping the tombstones, from one pinned generation.

    It runs in the bulk scope on the follower's thread, so no other generation publishes while it runs and the
    generation it read keeps serving until the swap.
    """
    from . import foreground_priority

    with foreground_priority.bulk():
        live = sorted(path for path, index in model.ids.items() if model.pages.get(index).live)
        foreground_priority.yield_in_bulk()
        pages = Chunked.of(model.pages.get(model.ids[path]) for path in live)
        ids = HashTrieMap({path: index for index, path in enumerate(live)})
        corpus = model.corpus
        if isinstance(corpus, catalogue_native.Corpus):
            # Native postings refer to the old numeric IDs. Rebuild them inside the same store snapshot.
            corpus = catalogue_native.Corpus.load(view.connection, ids)
        _publish(vault, replace(
            model, sequence=model.sequence + 1, epoch=model.epoch + 1,
            ids=ids, pages=pages, tombstones=0, corpus=corpus,
            ownership_paths=_ownership_index(vault.root, live),
            changed=frozenset(), moved=frozenset(), row_bytes=_bytes(live, model.entries),
            # A new epoch gives every page a new ID, so no kept verdict names its page any more.
            verdicts={}, verdicts_lock=threading.Lock(), id_epoch=object(), links=catalogue_adjacency.Cache(),
        ))
    with vault.lock:
        vault.compactions += 1
