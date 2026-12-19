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
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NamedTuple

from rpds import HashTrieMap

from . import change_journal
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

#: Caps on the read model's bytes, for one vault and for every vault in the process. Unset means no cap; the
#: release that ships the Rust core sets both defaults from the memory model (D8).
MAX_BYTES_ENV = "EVERMATTER_READ_MODEL_MAX_BYTES"
PROCESS_MAX_BYTES_ENV = "EVERMATTER_READ_MODEL_PROCESS_MAX_BYTES"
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


def _cap(name: str) -> int | None:
    value = (os.environ.get(name) or "").strip()
    if not value:
        return None
    try:
        return max(0, int(value))
    except ValueError:
        log.warning("invalid %s; no cap", name)
        return None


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
    entries: HashTrieMap
    tombstones: int
    #: The paths whose rows this generation changed against the one before it.
    changed: frozenset[str]
    #: The collections that commits since the generation before landed on.
    moved: frozenset[str]
    #: The memory model's count of this generation's bytes (D8): its rows and the path bytes they hold.
    bytes: int = 0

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
        #: The process cap dropped this vault's read model; its next request reloads it in bulk.
        self.evicted = False
        self.evictions = 0
        self.last_pinned = 0.0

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
    if model is None and vault.evicted:
        vault.count(EVICTED)
        vault.start()
        return None
    if values is None or context is None or model is None or model.generation != _generation(values, context):
        vault.count(GENERATION_MISMATCH)
        vault.start()
        return None
    cap = _cap(MAX_BYTES_ENV)
    if cap is not None and model.bytes > cap:
        vault.count(VAULT_CAP)
        return None
    if model.past_tombstone_bound():
        vault.count(TOMBSTONE_BOUND)
        vault.start()
        return None
    with vault.lock:
        vault.last_pinned = time.monotonic()
        if current == NATIVE:
            # No compiled core ships yet, so `native` serves the Python read model.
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
    return model, key


def _revisions(vault_root: Path) -> tuple[str | None, ...]:
    """The registry and overlay revisions at the request's store snapshot, read once per request."""
    from .vault_store import read as store_read
    from .vault_store import rederive

    with store_read.snapshot(Path(vault_root)) as view:
        found = view.memo.get(_REVISIONS_MEMO)
        if found is None:
            found = view.memo[_REVISIONS_MEMO] = tuple(sorted(rederive.recorded_revisions(view.connection).items()))
        return found


def wake(vault_root: Path) -> None:
    """Tell the vault's follower that something committed. Nothing happens with the switch `off`."""
    if mode() != OFF:
        _vault(vault_root).start()


def record_difference(vault_root: Path, lane: str, pairs: Iterable[tuple[Any, Any]]) -> None:
    """Record one parity difference: the lane and the differing pairs, never page text."""
    vault = _vault(vault_root)
    with vault.lock:
        vault.differences.append({"lane": lane, "pairs": [list(pair) for pair in pairs]})
        del vault.differences[:-DIFFERENCES_KEPT]


def status(vault_root: Path | None = None) -> dict[str, Any]:
    """What the read model holds and how it served: one vault's, or every vault's in this process.

    It reads counters alone, so a status call loads nothing.
    """
    if vault_root is not None:
        found = _vault(vault_root, create=False)
        return {"mode": mode(), "core": "absent", **(_vault_status(found) if found is not None else {})}
    with _VAULTS_LOCK:
        vaults = list(_VAULTS.values())
    return {"mode": mode(), "core": "absent", "vaults": [_vault_status(vault) for vault in vaults]}


def _vault_status(vault: _Vault) -> dict[str, Any]:
    model = vault.model
    with vault.lock:
        counters = {
            "fallbacks": dict(vault.fallbacks),
            MODULE_MISSING: vault.module_missing,
            "loading": vault.loading,
            "bulk_loads": vault.bulk_loads,
            "bulk_load_seconds": vault.bulk_load_seconds,
            "compactions": vault.compactions,
            "evictions": vault.evictions,
            "errors": vault.errors,
            "parity_differences": len(vault.differences),
        }
    if model is None:
        return {"generation": None, **counters}
    return {
        "generation": model.sequence,
        "epoch": model.epoch,
        "pages": model.live_pages(),
        "ids": len(model.ids),
        "tombstones": model.tombstones,
        "bytes": model.bytes,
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
    with _VAULTS_LOCK:
        vaults = list(_VAULTS.values())
        _VAULTS.clear()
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
    from .vault_store import read as store_read

    with store_read.snapshot(vault.root, join_request=False, holder=_HOLDER) as view:
        values = _store_values(view)
        model = vault.model
        if values is None:
            return
        identity, audit_point, lexical, txn = values
        if model is None or model.generation.identity != identity:
            _bulk_load(vault, view, values)
            return
        rows = context_catalogue.read_task_rows(vault.root, model.generation.context)
        if rows is None or rows.position is None:
            return
        now = Generation(identity, audit_point, lexical, rows.position, txn)
        if now == model.generation:
            if model.compaction_due():
                _compact(vault, model)
            return
        delta = _delta(view, model, now, rows)
        if delta is None:
            _bulk_load(vault, view, values)
            return
        changed, moved = delta
        lexical_rows = _lexical_rows(view.connection, changed)
        held = _store_held(view.connection, changed)
        entries = model.entries
        if rows.changed:
            for path in rows.changed:
                entries = entries.discard(path)
            for path, found in _grouped(rows.rows).items():
                entries = entries.insert(path, found)
        _publish(vault, _patched(model, now, changed, moved, lexical_rows, held, entries))
    if vault.model is not None and vault.model.compaction_due():
        _compact(vault, vault.model)


def _delta(view: Any, model: Model, now: Generation, rows: Any) -> tuple[frozenset[str], frozenset[str]] | None:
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
    return frozenset(path for path in (*lexical, *audited[1], *rows.changed) if path), committed[1]


def _patched(
    model: Model, now: Generation, changed: frozenset[str], moved: frozenset[str],
    lexical: Mapping[str, tuple[bool, bool, bool]], held: set[str], entries: HashTrieMap,
) -> Model:
    """The next generation: `model` with the rows of `changed` read again, sharing every untouched chunk."""
    sequence = model.sequence + 1
    ids, tombstones, rows = model.ids, model.tombstones, {}
    next_id = len(model.pages)
    size = model.bytes + ENTRY_ROW_BYTES * sum(
        len(entries.get(path, ())) - len(model.entries.get(path, ())) for path in changed
    )
    for path in sorted(changed):
        found = ids.get(path)
        before = None if found is None else model.pages.get(found)
        row = _row(path, lexical.get(path), path in held, path in entries, sequence)
        if row is None:
            if before is not None and before.live:
                rows[found] = PageRow(path, False, changed=sequence)
                tombstones += 1
            continue
        if found is None:
            found, next_id = next_id, next_id + 1
            ids = ids.insert(path, found)
            size += _row_bytes(path)
        elif not before.live:
            tombstones -= 1
        rows[found] = row
    return Model(
        now, sequence, model.epoch, ids, model.pages.updated(rows), entries, tombstones, changed, moved, size,
    )


def _row_bytes(path: str) -> int:
    return PAGE_ROW_BYTES + len(path.encode())


def _bytes(paths: Iterable[str], entries: Mapping[str, tuple[Any, ...]]) -> int:
    """The memory model's bytes of a generation with these IDs and entries (D8)."""
    return sum(_row_bytes(path) for path in paths) + ENTRY_ROW_BYTES * sum(len(found) for found in entries.values())


def _publish(vault: _Vault, model: Model) -> None:
    """Swap in `model` as the vault's newest generation, then hold the process within its cap.

    One reference assignment publishes: a request that pinned the generation before keeps reading it whole.
    """
    vault.model = model
    with vault.lock:
        vault.evicted = False
    cap = _cap(PROCESS_MAX_BYTES_ENV)
    if cap is None:
        return
    with _VAULTS_LOCK:
        held = [found for found in _VAULTS.values() if found.model is not None]
    total = sum(found.model.bytes for found in held)
    # The least recently pinned vault goes first, and the one that just published goes last.
    for found in sorted(held, key=lambda other: (other is vault, other.last_pinned)):
        if total <= cap:
            return
        total -= found.model.bytes
        with found.lock:
            found.model = None
            found.evicted = True
            found.evictions += 1


def _row(
    path: str, lexical: tuple[bool, bool, bool] | None, held: bool, has_entries: bool, sequence: int,
) -> PageRow | None:
    """A live page's row, or None when no catalogue and no store page names the path any more."""
    from .working_set_runtime import _is_raw_material

    if lexical is None and not held and not has_entries:
        return None
    in_kb, in_vault, navigation = lexical if lexical is not None else (False, False, False)
    return PageRow(path, True, in_kb, in_vault, navigation, _is_raw_material(path), held, sequence)


def _grouped(rows: Iterable[Any]) -> dict[str, tuple[Any, ...]]:
    """Task entries by path, in the entry-ID order that the catalogue read gives them. An entry with no path is no
    page's, and no request offers it."""
    grouped: dict[str, list[Any]] = {}
    for entry in rows:
        if entry.path:
            grouped.setdefault(entry.path, []).append(entry)
    return {path: tuple(found) for path, found in grouped.items()}


def _lexical_rows(conn: Any, paths: Iterable[str] | None) -> dict[str, tuple[bool, bool, bool]]:
    """`(in_kb, in_vault, navigation)` of the lexical catalogue's page rows: every row, or those of `paths`."""
    import json

    from . import foreground_priority, lexstore

    source = lexstore.lexical_source(conn, "pages")
    if paths is None:
        found = conn.execute(f"SELECT path, in_kb, in_vault, is_nav FROM {source}")
    else:
        found = conn.execute(
            f"SELECT path, in_kb, in_vault, is_nav FROM {source} WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(paths)),),
        )
    rows: dict[str, tuple[bool, bool, bool]] = {}
    for position, (path, in_kb, in_vault, navigation) in enumerate(found):
        if position and not position % BULK_YIELD_EVERY:
            foreground_priority.yield_in_bulk()
        rows[path] = (bool(in_kb), bool(in_vault), bool(navigation))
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


def _bulk_load(vault: _Vault, view: Any, values: tuple[tuple[str, str], int, change_journal.Position, int]) -> None:
    """Load the whole state at `view`'s snapshot in the bulk scope, and publish it as a new generation line.

    The load reads one pinned snapshot of each catalogue: the store's for the lexical rows and the store's pages,
    and one read transaction of the context catalogue. Requests serve from today's path until it publishes.
    """
    from . import context_catalogue, foreground_priority

    started = time.monotonic()
    with vault.lock:
        vault.loading = True
    try:
        with foreground_priority.bulk():
            lexical = _lexical_rows(view.connection, None)
            foreground_priority.yield_in_bulk()
            held = _store_held(view.connection, None)
            rows = context_catalogue.read_task_rows(vault.root)
            if rows is None or rows.position is None:
                return
            entries = _grouped(rows.rows)
            paths = sorted({*lexical, *held, *entries})
            before = vault.model
            epoch = 0 if before is None else before.epoch + 1
            pages = Chunked.of(_row(path, lexical.get(path), path in held, path in entries, 1) for path in paths)
            _publish(vault, Model(
                _generation(values, rows.position), 1, epoch,
                HashTrieMap({path: index for index, path in enumerate(paths)}), pages,
                HashTrieMap(entries), 0, frozenset(paths), frozenset(), _bytes(paths, entries),
            ))
    finally:
        with vault.lock:
            vault.loading = False
            vault.bulk_loads += 1
            vault.bulk_load_seconds = round(time.monotonic() - started, 3)


def _compact(vault: _Vault, model: Model) -> None:
    """Give every live page a new ID in a new epoch, dropping the tombstones, from one pinned generation.

    It runs in the bulk scope on the follower's thread, so no other generation publishes while it runs and the
    generation it read keeps serving until the swap.
    """
    from . import foreground_priority

    with foreground_priority.bulk():
        live = sorted(path for path, index in model.ids.items() if model.pages.get(index).live)
        foreground_priority.yield_in_bulk()
        pages = Chunked.of(model.pages.get(model.ids[path]) for path in live)
        _publish(vault, replace(
            model, sequence=model.sequence + 1, epoch=model.epoch + 1,
            ids=HashTrieMap({path: index for index, path in enumerate(live)}), pages=pages, tombstones=0,
            changed=frozenset(), moved=frozenset(), bytes=_bytes(live, model.entries),
        ))
    with vault.lock:
        vault.compactions += 1
