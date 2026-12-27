"""The derived index of whole names. Only the service with the store lease runs a pass."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
import unicodedata
from contextlib import closing, contextmanager
from dataclasses import dataclass
from functools import lru_cache, partial
from pathlib import Path

from . import bm25, foreground_priority, row_names, state_paths, structured_collections
from . import record_word_index as shared
from .collection_store import connection, runtime, typed_storage

log = logging.getLogger(__name__)
SIDECAR_NAME = ".row-names.sqlite"
SCHEMA_VERSION = 1
#: Stands in the file in place of `SCHEMA_VERSION` once damage was met: the read engine sees no mark of this process.
DAMAGED_VERSION = -1
COLLECTION_ROWS = 200_000
KEY_PART, WHOLE_KEY, TITLE = 1, 2, 4
#: The damaged files, each as it was when a reader or a pass met the damage. A later write makes it worth another try.
_DAMAGED: dict[Path, tuple[int, int] | None] = {}
#: The collections with a row that did not hold its name, by the generation, and whether a pass has to read them again.
_DOUBTED: dict[tuple[Path, str], tuple[int, bool]] = {}

_SCHEMA = (
    shared.COLLECTION_SCHEMA,
    "ALTER TABLE collections ADD COLUMN upper_rows INTEGER NOT NULL DEFAULT 0",
    """CREATE TABLE names (
        key TEXT NOT NULL, collection TEXT NOT NULL, field TEXT NOT NULL, row_id INTEGER NOT NULL,
        spelling TEXT NOT NULL, flags INTEGER NOT NULL,
        PRIMARY KEY(key, collection, field, row_id)
    ) WITHOUT ROWID, STRICT""",
    "CREATE INDEX by_row ON names(collection, row_id)",
    "CREATE INDEX by_spelling ON names(key, collection, field, spelling, row_id)",
    """CREATE TABLE counts (
        key TEXT NOT NULL, collection TEXT NOT NULL, field TEXT NOT NULL, flags INTEGER NOT NULL,
        n INTEGER NOT NULL, PRIMARY KEY(key, collection, field)
    ) WITHOUT ROWID, STRICT""",
    """CREATE TRIGGER added AFTER INSERT ON names BEGIN
        INSERT INTO counts VALUES(new.key,new.collection,new.field,new.flags,1)
        ON CONFLICT(key,collection,field) DO UPDATE SET n=n+1;
    END""",
    """CREATE TRIGGER removed AFTER DELETE ON names BEGIN
        UPDATE counts SET n=n-1 WHERE key=old.key AND collection=old.collection AND field=old.field;
        DELETE FROM counts WHERE key=old.key AND collection=old.collection AND field=old.field AND n=0;
    END""",
)


def sidecar_path(root: Path) -> Path:
    return state_paths.vault_state_dir(root) / SIDECAR_NAME


@lru_cache(maxsize=16)
def rules(stops: frozenset[str]) -> str:
    digest = hashlib.sha256(json.dumps(sorted(stops)).encode()).hexdigest()
    return f"1.{bm25.TOKENIZER_VERSION}.{unicodedata.unidata_version}.{digest}"


def fields(manifest) -> dict[str, int]:
    key = manifest.schema.natural_key
    title = manifest.title_lookup
    return {name: ((WHOLE_KEY if len(key) == 1 else KEY_PART) if name in key else 0)
            | (TITLE if title and title.field == name else 0)
            for name, _ in shared.indexable_fields(manifest)}


def reset(root: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{sidecar_path(root)}{suffix}").unlink(missing_ok=True)
    _DAMAGED.pop(root.resolve(), None)


def _stamp(root: Path) -> tuple[int, int] | None:
    try:
        found = sidecar_path(root).stat()
    except OSError:
        return None
    return found.st_ino, found.st_ctime_ns


def _version(root: Path) -> int | None:
    try:
        with closing(sqlite3.connect(f"{sidecar_path(root).as_uri()}?mode=ro", uri=True, timeout=0)) as db:
            return db.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error:
        return None


def damaged(root: Path) -> bool:
    """Whether the file is still the one that was marked, so that nobody has to read it before the next pass."""
    if not _DAMAGED:
        return False
    marked = root.resolve()
    return marked in _DAMAGED and (_DAMAGED[marked] == _stamp(root) or _version(root) == DAMAGED_VERSION)


def _mark(root: Path, error: Exception) -> bool:
    """Leave a damaged file to the next pass, which builds a new one. Whether the error is of that kind.

    The mark in this process counts alone where the file takes none, because it is locked, or damaged in its first page.
    The read engine cannot open a file with such a page either.
    """
    if not isinstance(error, sqlite3.Error) or not shared._is_damage(error):
        return False
    try:
        with closing(sqlite3.connect(f"{sidecar_path(root).as_uri()}?mode=rw", uri=True, timeout=0)) as db:
            db.execute(f"PRAGMA user_version={DAMAGED_VERSION}")
    except sqlite3.Error:
        log.info("could not mark the damaged index of row names in its file", exc_info=True)
    _DAMAGED[root.resolve()] = _stamp(root)
    return True


def doubt(root: Path, cid: str, generation: int) -> None:
    """A row did not hold the name that a current index has for it. No change of the collection shows that, so the next
    pass reads the whole collection again. Once for each generation, because the fault can also lie in the rows' own
    projection, which no pass over names mends."""
    doubted = root.resolve(), cid
    if _DOUBTED.get(doubted, (None,))[0] != generation:
        _DOUBTED[doubted] = generation, True
        request_pass(root)


def _objects(db: sqlite3.Connection) -> frozenset[tuple[str, str]]:
    return frozenset(db.execute("SELECT type, name FROM sqlite_schema"))


@lru_cache(maxsize=1)
def schema_objects() -> frozenset[tuple[str, str]]:
    """Every table, index and trigger of a whole index, by its type and name."""
    with closing(sqlite3.connect(":memory:")) as db:
        for statement in _SCHEMA:
            db.execute(statement)
        return _objects(db)


def _readable(db: sqlite3.Connection) -> bool:
    """Whether the file is of this version and holds every table, index and trigger of it."""
    return db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION and schema_objects() <= _objects(db)


@contextmanager
def _writer(root):
    state_paths.ensure_vault_state_dir(root)
    if root in _DAMAGED or _version(root) == DAMAGED_VERSION:
        reset(root)
    with closing(sqlite3.connect(sidecar_path(root), isolation_level=None, timeout=shared.BUSY_TIMEOUT_SECONDS)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        if not _readable(db):
            with shared._writing(db):
                db.execute("DROP TABLE IF EXISTS names")
                db.execute("DROP TABLE IF EXISTS counts")
                db.execute("DROP TABLE IF EXISTS collections")
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        yield db


def _visit(root, store, db, stops, now, before):
    cid = now.collection
    changed = None if before is None or before.uncovered else shared._changed(store, before.state, now)
    if changed == []:
        shared.write_state(db, now, None)
        return
    selected = fields(shared.manifest_at(store, root, now))
    # Most edits cost one seek. Count again only when the changed rows could take us past the bound.
    upper = COLLECTION_ROWS + 1
    if changed is not None:
        upper = db.execute("SELECT upper_rows FROM collections WHERE collection=?", (cid,)).fetchone()[0] + len(changed)
    if upper > COLLECTION_ROWS:
        upper = store.execute("SELECT count(*) FROM (SELECT 1 FROM items WHERE collection_id=? LIMIT ?)",
                              (cid, COLLECTION_ROWS + 1)).fetchone()[0]
    reason = shared.TOO_MANY_ROWS if upper > COLLECTION_ROWS else None
    shared.write_state(db, now, reason)
    db.execute("UPDATE collections SET upper_rows=? WHERE collection=?", (upper, cid))
    if changed is None or reason:
        db.execute("DELETE FROM names WHERE collection=?", (cid,))
    if reason:
        return
    for ids, rows in shared._batches(store, cid, changed):
        shared._go_on(root)
        db.executemany("DELETE FROM names WHERE collection=? AND row_id=?", ((cid, i) for i in ids))
        db.executemany("INSERT INTO names VALUES (?,?,?,?,?,?)", (
            (key, cid, name, row["row_id"], value, selected[name])
            for row in rows for name, value in json.loads(row["values_json"]).items()
            if name in selected and isinstance(value, str) for key in row_names.keys(value, stops)))


def run_pass(vault_root: Path, *, stop: threading.Event | None = None) -> bool:
    root = Path(vault_root).resolve()
    path = connection.store_path(root)
    if not row_names.enabled() or not path.exists() or not runtime.admitted(root):
        return False
    stops = row_names.stopwords(root)
    version = rules(stops)
    settled, started = True, time.monotonic()
    try:
        with foreground_priority.bulk(stop=stop), closing(connection.open_reader(path)) as store, _writer(root) as db:
            standing, _ = shared._standing(store)
            held = shared._held(db)
            for gone in held.keys() - {now.collection for now in standing}:
                shared._go_on(root)
                with shared._writing(db):
                    db.execute("DELETE FROM names WHERE collection=?", (gone,))
                    db.execute("DELETE FROM collections WHERE collection=?", (gone,))
            for now in standing:
                now = now._replace(rules=version)
                before = held.get(now.collection)
                doubted, again = _DOUBTED.get((root, now.collection), (None, False))
                if before and before.state == now and not again:
                    continue
                shared._go_on(root)
                before = None if again else before
                try:
                    settled &= shared.visit_settled(store, db, now, before, partial(_visit, root, store, db, stops))
                except (structured_collections.CollectionError, typed_storage.TypedStorageError, ValueError):
                    log.warning("could not read a collection for row names", exc_info=True)
                    with shared._writing(db):
                        db.execute("DELETE FROM names WHERE collection=?", (now.collection,))
                        shared.write_state(db, now, "unreadable")
                if again and settled:
                    _DOUBTED[root, now.collection] = doubted, False
    except foreground_priority.BulkCancelled:
        return False
    except (sqlite3.Error, OSError, connection.CollectionStoreError, connection.CollectionStoreUnavailable) as error:
        _mark(root, error)
        log.warning("could not finish the pass over row names", exc_info=True)
        return False
    if not settled:
        request_pass(root, rest=time.monotonic() - started)
    return settled


_runner = shared.PassRunner("evermatter-row-names", lambda root, stop: run_pass(root, stop=stop))
request_pass, stop = _runner.request_pass, _runner.stop


def start(vault_root: Path) -> None:
    _runner.start(vault_root, request_pass)


@dataclass(frozen=True)
class Snapshot:
    db: sqlite3.Connection | None
    stops: frozenset[str]
    current: set[str]
    behind: set[str]
    uncovered: set[str]
    generations: dict[str, int]


@contextmanager
def snapshot(root: Path, store: sqlite3.Connection):
    """Pin the index before comparing its states with the caller's store snapshot.

    The caller reads the index after this has opened it, so a damaged page can show up there first. That error marks the
    file, asks for a pass and goes on to the caller. A marked file is not read again: all its collections are behind. An
    error of that kind from the caller's store marks the index too, which costs one new build of a derived file.
    """
    stops = row_names.stopwords(root)
    version = rules(stops)
    db, held = None, {}
    try:
        if not damaged(root):
            try:
                db = sqlite3.connect(f"{sidecar_path(root).as_uri()}?mode=ro", uri=True, timeout=0, isolation_level=None)
                db.execute("BEGIN")
                if _readable(db):
                    held = shared._held(db)
            except sqlite3.Error as error:
                _mark(root, error)
        standing, derived = shared._standing(store)
        current, behind, uncovered = set(), set(), set(derived)
        for now in standing:
            read = held.get(now.collection)
            if read is None or not shared._current(store, read.state, now._replace(rules=version)):
                behind.add(now.collection)
            elif read.uncovered:
                uncovered.add(now.collection)
            else:
                current.add(now.collection)
        if behind or held.keys() - current - uncovered:
            request_pass(root)
        try:
            yield Snapshot(db, stops, current, behind, uncovered, {s.collection: s.generation for s in standing})
        except sqlite3.Error as error:
            if _mark(root, error):
                request_pass(root)
            raise
    finally:
        if db is not None:
            db.close()
