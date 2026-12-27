"""The derived index of whole names. Only the service with the store lease runs a pass."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import unicodedata
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import bm25, foreground_priority, row_names, state_paths, structured_collections
from . import record_word_index as shared
from .collection_store import connection, runtime, typed_storage

log = logging.getLogger(__name__)
SIDECAR_NAME = ".row-names.sqlite"
SCHEMA_VERSION = 1
COLLECTION_ROWS = 200_000
KEY_PART, WHOLE_KEY, TITLE = 1, 2, 4
_DAMAGED: set[Path] = set()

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
    _DAMAGED.discard(root)


@contextmanager
def _writer(root):
    state_paths.ensure_vault_state_dir(root)
    if root in _DAMAGED:
        reset(root)
    with closing(sqlite3.connect(sidecar_path(root), isolation_level=None, timeout=shared.BUSY_TIMEOUT_SECONDS)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            with shared._writing(db):
                db.execute("DROP TABLE IF EXISTS names")
                db.execute("DROP TABLE IF EXISTS counts")
                db.execute("DROP TABLE IF EXISTS collections")
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        yield db


def _visit(root, store, db, now, before, stops):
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
                if before and before.state == now:
                    continue
                shared._go_on(root)
                try:
                    with shared._writing(db):
                        _visit(root, store, db, now, before, stops)
                except (structured_collections.CollectionError, typed_storage.TypedStorageError, ValueError):
                    log.warning("could not read a collection for row names", exc_info=True)
                    with shared._writing(db):
                        db.execute("DELETE FROM names WHERE collection=?", (now.collection,))
                        shared.write_state(db, now, "unreadable")
    except foreground_priority.BulkCancelled:
        return False
    except (sqlite3.Error, OSError, connection.CollectionStoreError, connection.CollectionStoreUnavailable) as error:
        if isinstance(error, sqlite3.Error) and shared._is_damage(error):
            _DAMAGED.add(root)
        log.warning("could not finish the pass over row names", exc_info=True)
        return False
    return True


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
    """Pin the index before comparing its states with the caller's store snapshot."""
    stops = row_names.stopwords(root)
    version = rules(stops)
    db, held = None, {}
    try:
        try:
            db = sqlite3.connect(f"{sidecar_path(root).as_uri()}?mode=ro", uri=True, timeout=0, isolation_level=None)
            db.execute("BEGIN")
            if db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
                held = shared._held(db)
        except sqlite3.Error as error:
            if shared._is_damage(error):
                _DAMAGED.add(root.resolve())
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
        yield Snapshot(db, stops, current, behind, uncovered, {s.collection: s.generation for s in standing})
    finally:
        if db is not None:
            db.close()
