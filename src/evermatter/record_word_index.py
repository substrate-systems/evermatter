"""The word index over Records rows: a derived file that narrows the rows which `record_words.select` sees.

OpenSpec find-words-inside-records, decisions 1 to 4. `.record-words.sqlite` holds one entry for each indexed value of
a current row, and for each collection the state of the store that was read. `run_pass` is the only writer, and it runs
only while this process holds the writer lease. `offered` only reads. It decides no match: it returns whole rows, one
more than each bound of the rules, and says which collections it could not vouch for. Losing the file costs one pass.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple

from . import bm25, collection_profiles, foreground_priority, state_paths, structured_collections
from .collection_store import connection, runtime, schema, typed_storage
from .governance.principal import owner_local_thread
from .record_words import WORD_ROWS, Row, Value, Word, value_of

log = logging.getLogger(__name__)

SIDECAR_NAME = ".record-words.sqlite"
SCHEMA_VERSION = 1
#: The rules that an entry was made by: the tokenizer's version, then this index's own. Raise the second when
#: `record_words.value_of` or the choice of fields gives another entry for the same row.
RULES = f"{bm25.TOKENIZER_VERSION}.1"
#: A collection with more rows than this is not indexed.
COLLECTION_ROWS = 20_000
#: Why a collection is never covered. A collection with no indexable field has nothing to find.
TOO_MANY_ROWS, NO_FIELD, DERIVED = "too_many_rows", "no_field", "derived"
#: Starts within this many seconds make one pass.
JOIN_SECONDS = 2.0
#: Rows read from the store at a time, each batch in a read of its own.
BATCH_ROWS = 500
#: How often one pass reads a collection that keeps changing. The second read takes in what was saved during the first,
#: and the third what was saved during the second, which is short after a save. A collection that still changes is in an
#: import: each of its reads can be a full one, and none of them would be the last.
ROUNDS = 3
BUSY_TIMEOUT_SECONDS = 1.0
STOP_SECONDS = 2.0
#: How long after a pass that failed the next one starts without a commit or a reader that asks for it.
RETRY_SECONDS = 60.0

#: An entry's rowid says where its value stands: ((collection number * _ROWS) + row id) * _POSITIONS + field position.
#: So the entries of a row, and those of a collection, are one range, and a lookup inside a collection stops at its bound.
_POSITIONS, _ROWS = 1 << 8, 1 << 40
_LAST_ENTRY = (1 << 63) - 1

COLLECTION_SCHEMA = """CREATE TABLE collections (
        number INTEGER PRIMARY KEY,
        collection TEXT NOT NULL UNIQUE,
        instance TEXT NOT NULL,
        generation INTEGER NOT NULL,
        head TEXT NOT NULL,
        head_txn INTEGER NOT NULL,
        manifest_version INTEGER NOT NULL,
        rules TEXT NOT NULL,
        uncovered TEXT
    ) STRICT"""

# `stems` holds the stems of the value's spaced words. `runs` holds the bigrams of its unspaced runs, and a newline ends
# each run, because the majority rule is per run and a run without content bigrams still counts as one. Stems hold only
# letters, digits and marks, so the ascii tokenizer, which folds and splits nothing outside ASCII, keeps each verbatim.
_SCHEMA = (
    "CREATE VIRTUAL TABLE entries USING fts5(stems, runs, kind UNINDEXED, changed UNINDEXED, "
    "tokenize='ascii', detail=none, columnsize=0)",
    COLLECTION_SCHEMA,
)


class State(NamedTuple):
    """What of a collection was read, or stands in the store now: `head` is the event of its transaction `head_txn`."""

    collection: str
    instance: str
    generation: int
    head: str
    head_txn: int
    manifest_version: int
    rules: str = RULES

    def defines_as(self, other: State) -> bool:
        """Whether both states have the same store, fields and rules, so that only rows can differ."""
        return (self.instance, self.manifest_version, self.rules) == (other.instance, other.manifest_version, other.rules)


class _Held(NamedTuple):
    number: int
    state: State
    uncovered: str | None


@dataclass(frozen=True)
class Offer:
    """The rows that the index offers for a turn, and what it cannot vouch for."""

    rows: tuple[Row, ...] = ()
    #: The words that were looked up in full, a prefix of the turn's words. Give these to `record_words.select`, not the
    #: turn's: a word whose lookup was cut would look rarer than it is.
    words: tuple[Word, ...] = ()
    #: Whether the deadline cut the lookup, so that `words` is not the whole turn.
    cut: bool = False
    #: The Records collections that the index has not read, or not read as they stand now, and those that it still holds
    #: although the store does not.
    behind: tuple[str, ...] = ()
    #: The Records collections that the index never covers, each with its reason.
    uncovered: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


# ------------------------------------------------------------------ the file


def sidecar_path(vault_root: Path) -> Path:
    return state_paths.vault_state_dir(vault_root) / SIDECAR_NAME


#: The vaults whose file a lookup found damaged, until a pass drops the file.
_DAMAGED: set[Path] = set()


def reset(vault_root: Path) -> None:
    """Drop the file; the next pass builds it again."""
    base = sidecar_path(vault_root)
    for suffix in ("", "-wal", "-shm"):
        with contextlib.suppress(OSError):
            Path(f"{base}{suffix}").unlink()
    _DAMAGED.discard(Path(vault_root).resolve())


def _error_code(error: sqlite3.Error) -> int:
    return getattr(error, "sqlite_errorcode", 0) & 0xFF


def _is_damage(error: sqlite3.Error) -> bool:
    return _error_code(error) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


@contextlib.contextmanager
def _writing(index: sqlite3.Connection) -> Iterator[None]:
    index.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if index.in_transaction:
            index.execute("ROLLBACK")
        raise
    index.execute("COMMIT")


def _open(vault_root: Path) -> sqlite3.Connection:
    state_paths.ensure_vault_state_dir(vault_root)
    index = sqlite3.connect(sidecar_path(vault_root), timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
    try:
        index.execute("PRAGMA journal_mode=WAL")
        index.execute("PRAGMA synchronous=NORMAL")
        if index.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            with _writing(index):
                for table in ("entries", "collections"):
                    index.execute(f"DROP TABLE IF EXISTS {table}")  # noqa: S608 - the two table names above
                for statement in _SCHEMA:
                    index.execute(statement)
                index.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        return index
    except BaseException:
        index.close()
        raise


def _held(index: sqlite3.Connection) -> dict[str, _Held]:
    rows = index.execute("SELECT number, uncovered, collection, instance, generation, head, head_txn, manifest_version, "
                         "rules FROM collections")
    return {state[0]: _Held(number, State(*state), uncovered) for number, uncovered, *state in rows}


# ------------------------------------------------------------------ the store


def _standing(store: sqlite3.Connection, collection: str | None = None) -> tuple[list[State], list[str]]:
    """The state of every Records collection that the store holds, or of one, and the ids of its derived ones.

    The rows of a derived collection live in a file of their own, which this index does not read.
    """
    only, one = ("", ()) if collection is None else ("AND c.collection_id=? ", (collection,))
    rows = store.execute(
        "SELECT c.derived, c.collection_id, coalesce((SELECT value FROM store_meta WHERE key=?), ''), c.generation, "
        "c.audit_head, (SELECT coalesce(max(t.txn_id), 0) FROM txns t WHERE t.collection_id=c.collection_id), "
        f"c.manifest_version FROM collections c WHERE c.type_name=? {only}ORDER BY c.collection_id",  # noqa: S608
        (schema.META_INSTANCE_ID, collection_profiles.RECORDS_PROFILE.name, *one)).fetchall()
    return [State(*state) for derived, *state in rows if not derived], [row[1] for row in rows if row[0]]


def _changed(store: sqlite3.Connection, read: State, now: State) -> list[int] | None:
    """The ids of the rows that changed after `read`, or None when only a full read can tell.

    A transaction that keeps the generation changed no row. One that moved it and names no row, such as an import,
    could have changed any. An event that no longer stands at its transaction says that the store was restored.
    """
    if not read.defines_as(now) or store.execute(
            "SELECT 1 FROM txns WHERE txn_id=? AND collection_id=? AND event_hash=?",
            (read.head_txn, read.collection, read.head)).fetchone() is None:
        return None
    ids = {row_id for (row_id,) in store.execute(
        "SELECT e.row_id FROM txns t LEFT JOIN audit_effects e ON e.txn_id=t.txn_id "
        "WHERE t.collection_id=? AND t.txn_id>? AND t.txn_id<=? AND t.generation_after<>t.generation_before",
        (read.collection, read.head_txn, now.head_txn))}
    return None if None in ids else sorted(ids)


def _current(store: sqlite3.Connection, read: State, now: State) -> bool:
    return read == now or (read.generation == now.generation and _changed(store, read, now) == [])


def indexable_fields(manifest: structured_collections.CollectionManifest) -> list[tuple[str, bool]]:
    """The fields whose text is indexed, in the order of the schema, each with whether it names the row.

    A row is named by its natural key, by the field that its presentation takes as the title, and by the field that its
    title lookup reads. Whoever checks a row of an `Offer` against the row's current values takes the fields from here too.
    A field that refers to another row or page is left out, because a reply never shows its text.
    """
    names = set(manifest.schema.natural_key)
    if manifest.item_presentation is not None:
        names.add(manifest.item_presentation.title.field)
    if manifest.title_lookup is not None:
        names.add(manifest.title_lookup.field)
    return [(name, name in names) for name, spec in manifest.schema.fields.items()
            if spec.type == "string" and spec.references is None]


def manifest_at(store: sqlite3.Connection, root: Path, now: State) -> structured_collections.CollectionManifest:
    path, text = store.execute(
        "SELECT c.manifest_path, m.manifest_text FROM collections c JOIN collection_manifests m "
        "ON m.collection_id=c.collection_id WHERE c.collection_id=? AND m.manifest_version=?",
        (now.collection, now.manifest_version)).fetchone()
    return structured_collections.parse_manifest_bytes(root, path, text.encode())


def _fields(store: sqlite3.Connection, root: Path, now: State) -> list[tuple[str, bool]]:
    return indexable_fields(manifest_at(store, root, now))


def _batches(store: sqlite3.Connection, collection: str, changed: list[int] | None) -> Iterator[tuple[list[int], list[dict[str, Any]]]]:
    """The ids asked for and their current rows: the `changed` rows, or every row of the collection.

    A batch is a read of its own, so a long pass pins no snapshot of the store. `visit_settled` reads the rows again that
    a commit changed in between.
    """
    if changed is not None:
        for at in range(0, len(changed), BATCH_ROWS):
            ids = changed[at:at + BATCH_ROWS]
            yield ids, _rows(store, f"collection_id=? AND row_id IN ({','.join('?' * len(ids))})", (collection, *ids))
        return
    after = 0
    while rows := _rows(store, "collection_id=? AND row_id>? ORDER BY row_id LIMIT ?", (collection, after, BATCH_ROWS)):
        yield [], rows
        after = rows[-1]["row_id"]


def _rows(store: sqlite3.Connection, where: str, parameters: tuple) -> list[dict[str, Any]]:
    columns = ("row_id", "collection_id", "item_key", "values_json", "encoding", "updated_txn")
    store.execute("BEGIN")
    try:
        found = store.execute(f"SELECT {','.join(columns)} FROM items WHERE {where}", parameters).fetchall()  # noqa: S608
        return typed_storage.hydrate(store, [dict(zip(columns, row, strict=True)) for row in found])
    finally:
        store.execute("COMMIT")


# ------------------------------------------------------------------ the pass


def run_pass(vault_root: Path, *, stop: threading.Event | None = None) -> bool:
    """Bring the index to the store, one commit for each collection. False when the pass was cut or left one unread.

    What a cut pass committed stays, so the next one goes on with the collections that still differ.
    """
    root = Path(vault_root).resolve()
    path = connection.store_path(root)
    if not path.exists() or not runtime.admitted(root):
        return False
    complete, settled, started = True, True, time.monotonic()
    if root in _DAMAGED:
        reset(root)
    try:
        with foreground_priority.bulk(stop=stop), closing(connection.open_reader(path)) as store, \
                closing(_open(root)) as index:
            standing, _derived = _standing(store)
            held = _held(index)
            for gone in held.keys() - {now.collection for now in standing}:
                _forget(index, held[gone])
            for now in standing:
                before = held.get(now.collection)
                if before is not None and before.state == now:
                    continue
                _go_on(root)
                try:
                    settled &= visit_settled(store, index, now, before, functools.partial(_visit, store, index, root))
                except (structured_collections.CollectionError, typed_storage.TypedStorageError):
                    # One collection that cannot be read stays behind; it must not keep the others from the index.
                    log.warning("a Records collection could not be read into the word index", exc_info=True)
                    complete = False
    except foreground_priority.BulkCancelled:
        return False
    except sqlite3.DatabaseError as error:
        if _is_damage(error):
            reset(root)
        log.warning("the word index pass ended early", exc_info=True)
        return False
    except (connection.CollectionStoreError, connection.CollectionStoreUnavailable):
        log.info("the word index pass could not read the collection store", exc_info=True)
        return False
    if not settled:
        request_pass(root, rest=time.monotonic() - started)
    return complete and settled


def _go_on(root: Path) -> None:
    """Give way to foreground work, and end the pass when it was stopped or this process lost the lease."""
    foreground_priority.yield_to_foreground()
    if not runtime.admitted(root):
        raise foreground_priority.BulkCancelled


def write_state(index: sqlite3.Connection, now: State, uncovered: str | None) -> int:
    return index.execute(
            f"INSERT INTO collections (uncovered, {', '.join(State._fields)}) VALUES (?,?,?,?,?,?,?,?) "  # noqa: S608
            "ON CONFLICT (collection) DO UPDATE SET uncovered=excluded.uncovered, instance=excluded.instance, "
            "generation=excluded.generation, head=excluded.head, head_txn=excluded.head_txn, "
            "manifest_version=excluded.manifest_version, rules=excluded.rules RETURNING number",
            (uncovered, *now)).fetchone()[0]


class _Moving(Exception):
    """A collection changed during each read of it."""


def visit_settled(store: sqlite3.Connection, index: sqlite3.Connection, now: State, before: _Held | None,
                  visit: Callable[[State, _Held | None], None]) -> bool:
    """Read one collection into the index in one commit, and again while the store has moved on from the state read.
    False when it still moved after `ROUNDS` reads. The index then keeps what it held of it before, so it stays behind.

    A batch can hold a row that a commit changed after `now` was read. Recorded as `now`, the old value would be missing
    for a reader that stands at `now`, and for good in a store that is restored to it. The state never comes back to one
    that it has left, so rows read between two equal states are the rows of that state.
    """
    with contextlib.suppress(_Moving), _writing(index):
        for _ in range(ROUNDS):
            visit(now, before)
            later = _standing(store, now.collection)[0]
            if later == [now._replace(rules=RULES)]:
                return True
            if not later:
                # The collection left the store. The commit that took it away asks for the next pass.
                raise foreground_priority.BulkCancelled
            before, now = _held(index)[now.collection], later[0]._replace(rules=now.rules)
        raise _Moving
    return False


def _visit(store: sqlite3.Connection, index: sqlite3.Connection, root: Path, now: State, before: _Held | None) -> None:
    """Read the rows of one collection that changed since `before`, and record `now` as the state that was read."""
    changed = None if before is None or before.uncovered else _changed(store, before.state, now)
    fields, uncovered = [], None
    if changed != []:
        fields = _fields(store, root, now)
        rows = store.execute("SELECT count(*) FROM (SELECT 1 FROM items WHERE collection_id=? LIMIT ?)",
                             (now.collection, COLLECTION_ROWS + 1)).fetchone()[0]
        uncovered = NO_FIELD if not fields else TOO_MANY_ROWS if rows > COLLECTION_ROWS else None
    number = write_state(index, now, uncovered)
    if uncovered or changed is None:
        _drop(index, number * _ROWS, _ROWS)
    if uncovered:
        return
    for ids, rows in _batches(store, now.collection, changed):
        _go_on(root)
        for row_id in ids:
            _drop(index, number * _ROWS + row_id)
        index.executemany(
            "INSERT INTO entries (rowid, stems, runs, kind, changed) VALUES (?,?,?,?,?)",
            [((number * _ROWS + row["row_id"]) * _POSITIONS + position, *_written(value), row["updated_txn"])
             for row in rows for position, value in _values(fields, json.loads(row["values_json"]))])


def _forget(index: sqlite3.Connection, gone: _Held) -> None:
    with _writing(index):
        _drop(index, gone.number * _ROWS, _ROWS)
        index.execute("DELETE FROM collections WHERE number=?", (gone.number,))


def _drop(index: sqlite3.Connection, first: int, rows: int = 1) -> None:
    index.execute("DELETE FROM entries WHERE rowid BETWEEN ? AND ?", (first * _POSITIONS, (first + rows) * _POSITIONS - 1))


def _values(fields: list[tuple[str, bool]], values: Mapping[str, Any]) -> Iterator[tuple[int, Value]]:
    for position, (name, names_row) in enumerate(fields):
        text = values.get(name)
        if type(text) is str and (value := value_of(text, names_row=names_row)) is not None:
            yield position, value


def _written(value: Value) -> tuple[str, str, str]:
    return " ".join(sorted(value.stems)), "".join(" ".join(sorted(run)) + "\n" for run in value.runs), value.kind


def _parsed(stems: str, runs: str, kind: str) -> Value:
    return Value(kind, frozenset(stems.split()), tuple(frozenset(run.split()) for run in runs.split("\n")[:-1]))


# ------------------------------------------------------------------ the starts of a pass


@dataclass(eq=False)
class _Passes:
    """The passes of one vault that this process serves. `asked` is when the oldest start came that no pass took yet, and
    `failed` whether the last pass did not end."""

    root: Path
    stop: threading.Event = field(default_factory=foreground_priority.StopEvent)
    asked: float | None = None
    thread: threading.Thread | None = None
    failed: bool = False


_LOCK = threading.Lock()


class PassRunner:
    """Coalesce requests for one index, with a separate worker for each served store."""

    def __init__(self, name: str, run: Callable):
        self.name = name
        self.run = run
        self.served: dict[Path, _Passes] = {}

    def start(self, vault_root: Path, request: Callable[[Path], bool]) -> None:
        root = Path(vault_root).resolve()
        with _LOCK:
            self.served.setdefault(root, _Passes(root))
        runtime.follow_commits(request)
        request(root)

    def request_pass(self, vault_root: Path, *, rest: float = 0.0) -> bool:
        """Ask for a pass, `rest` seconds from now. A pass that left a collection behind gives the seconds that it ran, so
        that such passes take at most half of the time of a long import. `asked` is then the end of the rest, and no
        commit in between makes it shorter."""
        with _LOCK:
            passes = self.served.get(Path(vault_root).resolve())
            if passes is None:
                return False
            if passes.asked is None or rest:
                passes.asked = time.monotonic() + rest
            if passes.thread is None:
                thread = threading.Thread(target=owner_local_thread(self._run), args=(passes,), name=self.name, daemon=True)
                try:
                    thread.start()
                except RuntimeError:
                    log.warning("%s could not start", self.name, exc_info=True)
                    return False
                passes.thread = thread
            return True

    def stop(self, vault_root: Path) -> None:
        with _LOCK:
            passes = self.served.pop(Path(vault_root).resolve(), None)
            thread = None if passes is None else passes.thread
        if passes is not None:
            passes.stop.set()
        if thread is not None:
            thread.join(STOP_SECONDS)

    def _run(self, passes: _Passes) -> None:
        while True:
            with _LOCK:
                if passes.asked is None or passes.stop.is_set():
                    passes.thread = None
                    return
                wait = passes.asked + JOIN_SECONDS - time.monotonic()
            if passes.stop.wait(max(0.0, wait)):
                continue
            with _LOCK:
                passes.asked = None
            done = False
            try:
                done = self.run(passes.root, stop=passes.stop)
            except Exception:  # noqa: BLE001 - the index is derived; recall says that it is behind, and the next start tries again
                log.warning("%s failed", self.name, exc_info=True)
            if not done and not passes.failed and not passes.stop.is_set():
                # The read engine answers from an index that is behind and asks for no pass, so a store at rest would
                # stay so. One more pass, because an error that lasts would fail each of them.
                again = threading.Timer(RETRY_SECONDS, self.request_pass, (passes.root,))
                again.daemon = True
                with contextlib.suppress(RuntimeError):  # no thread left for it
                    again.start()
            passes.failed = not done


_runner = PassRunner("exomem-record-word-index", lambda root, stop: run_pass(root, stop=stop))
_SERVED = _runner.served
request_pass, stop = _runner.request_pass, _runner.stop


def start(vault_root: Path) -> None:
    _runner.start(vault_root, request_pass)


# ------------------------------------------------------------------ the lookup


def offered(vault_root: Path, words: Sequence[Word], named: Collection[str] = (), *,
            uncommon: Collection[str] | Callable[[list[str]], Collection[str]] | None = None, deadline: float | None = None,
            store: sqlite3.Connection | None = None) -> Offer:
    """The rows that the rules need to see for these words, and the collections that the index cannot vouch for.

    For each stem, for each pair of stems of different words in one value, and for each stem inside each collection of
    `named`, the rows that hold it up to one more than the bound. `uncommon` holds the stems that few pages hold, as
    `record_words.select` takes it: no other stem makes a pair there, so none is looked up here. Without it every pair is.
    It may be a function that gives them for the stems that some row holds. It is called only when there is such a stem, so
    a message that no row shares a word with costs no count of pages.

    It writes nothing and waits for nobody: a file that is missing, busy, damaged or of another version offers no row
    and leaves every collection behind. `deadline` is a `time.monotonic` value; from then on the lookup stops, and
    `words` says how far it came. `store` is the caller's open reader of the collection store, used instead of a new one.
    An error of that store is raised, because the caller reads it too.
    """
    root = Path(vault_root).resolve()
    path = connection.store_path(root)
    if store is None and not path.exists():
        return Offer(words=tuple(words))
    held: dict[str, _Held] = {}
    rows: tuple[Row, ...] = ()
    looked_up = len(words)
    try:
        with closing(_read_only(root)) as index:
            index.execute("BEGIN")
            if index.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
                held = _held(index)
                if callable(uncommon):
                    present = _present(index, dict.fromkeys(stem for word in words for stem in word.stems), deadline)
                    uncommon = uncommon(present) if present else ()
                rows, looked_up = _lookup(index, held, words, named, uncommon, deadline)
    except sqlite3.Error as error:
        log.debug("the word index could not be read", exc_info=True)
        if _is_damage(error):
            # A pass that has no changed row to read would not meet the damage, so it is told.
            _DAMAGED.add(root)
        held, rows, looked_up = {}, (), len(words)
    # The store is read after the index, so a commit in between can only make a collection look behind. So does a
    # caller's reader whose snapshot is older than the index.
    behind: list[str] = []
    with connection.store_reader(path, runtime.reader_pool(root, path)) if store is None \
            else contextlib.nullcontext(store) as reader:
        standing, derived = _standing(reader)
        uncovered = dict.fromkeys(derived, DERIVED)
        for now in standing:
            read = held.get(now.collection)
            if read is not None and read.uncovered and read.state.defines_as(now):
                uncovered[now.collection] = read.uncovered
            elif read is None or not _current(reader, read.state, now):
                behind.append(now.collection)
    # A collection that left the store after the last pass. Its rows may stand in the place of others within a bound.
    gone = held.keys() - {now.collection for now in standing}
    if gone:
        behind.extend(sorted(gone))
        rows = tuple(row for row in rows if row.collection not in gone)
    return Offer(rows, tuple(words[:looked_up]), looked_up < len(words), tuple(behind), MappingProxyType(uncovered))


def _read_only(root: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{sidecar_path(root).as_uri()}?mode=ro", uri=True, timeout=0, isolation_level=None)


def _present(index: sqlite3.Connection, stems: Iterable[str], deadline: float | None) -> list[str]:
    """The stems that some row holds. A stem that the deadline leaves unread counts as held."""
    return [stem for stem in stems if (deadline is not None and time.monotonic() >= deadline) or index.execute(
        "SELECT 1 FROM entries WHERE entries MATCH ? LIMIT 1", (f'"{stem}"',)).fetchone()]


class _Late(Exception):
    """The deadline came during a lookup."""


def _lookup(index: sqlite3.Connection, held: Mapping[str, _Held], words: Sequence[Word], named: Collection[str],
            uncommon: Collection[str] | None, deadline: float | None) -> tuple[tuple[Row, ...], int]:
    """The rows of the words that were looked up in full, first words first, and the number of those words."""
    collections = {entry.number: name for name, entry in held.items()}
    inside = [number for number, name in collections.items() if name in named]
    rows: dict[int, Row] = {}
    #: Whether more rows hold a stem than were read. Only then can a pair, or a named collection, add a row to it.
    common: dict[str, bool] = {}
    #: The earlier words, each with its stems that can make a pair.
    earlier: list[tuple[Word, list[str]]] = []
    paired: set[frozenset[str]] = set()

    def late() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    def holding(*stems: str, number: int | None = None) -> set[int]:
        if late():
            raise _Late
        return _holding(index, stems, number)

    index.set_progress_handler(late, 200)
    for word in words:
        found: set[int] = set()
        try:
            for stem in word.stems:
                if stem in common:
                    continue
                first = holding(stem)
                found |= first
                common[stem] = len(first) > WORD_ROWS
                if common[stem]:
                    found = found.union(*(holding(stem, number=number) for number in inside))
            pairing = [stem for stem in word.stems if common[stem] and (uncommon is None or stem in uncommon)]
            for other, stems in earlier:
                # A stem that both words have is one word said twice, and no pair.
                pairs = {frozenset((one, two)) for one in stems if one not in word.stems
                         for two in pairing if two not in other.stems}
                found = found.union(*(holding(*pair) for pair in pairs - paired))
                paired |= pairs
            read = {key: _row(index, collections, key) for key in sorted(found - rows.keys())}
        except _Late:
            break
        except sqlite3.OperationalError as error:
            if _error_code(error) != sqlite3.SQLITE_INTERRUPT:
                raise
            break
        rows |= read
        earlier.append((word, pairing))
    return tuple(rows.values()), len(earlier)


def _holding(index: sqlite3.Connection, stems: tuple[str, ...], number: int | None = None) -> set[int]:
    """The first rows, one more than the bound, that hold all `stems` in one value; inside one collection if given."""
    first, last = (0, _LAST_ENTRY) if number is None else (
        number * _ROWS * _POSITIONS, (number + 1) * _ROWS * _POSITIONS - 1)
    match = " ".join(f'"{stem}"' for stem in stems)
    return {key for (key,) in index.execute(
        f"SELECT DISTINCT rowid / {_POSITIONS} FROM entries WHERE entries MATCH ? AND rowid BETWEEN ? AND ? LIMIT ?",
        (match, first, last, WORD_ROWS + 1))}


def _row(index: sqlite3.Connection, collections: Mapping[int, str], key: int) -> Row:
    entries = index.execute("SELECT changed, stems, runs, kind FROM entries WHERE rowid BETWEEN ? AND ? ORDER BY rowid",
                            (key * _POSITIONS, (key + 1) * _POSITIONS - 1)).fetchall()
    number, row_id = divmod(key, _ROWS)
    return Row(collections[number], row_id, entries[0][0], tuple(_parsed(*entry[1:]) for entry in entries))
