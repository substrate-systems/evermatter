"""What one save changes in a copy of a real store, read without imaging the store, and the way back to the copy.

A real store is too large to read whole around each save. Here every writer connection reports the key of each row
that it touches, through TEMP triggers that live and die with the connection. A reader opened before the save and
held open still sees the state before it, and a reader opened after it sees the state after it, so the changed rows
are read by key from both. The saves stay in the write-ahead log: no connection copies it into the main file, because
the automatic checkpoint is off and the held reader blocks every other one. Dropping the log is then the whole undo
of the store, and `Undo` proves by the main file's hash that nothing got through.

The engine saves on a connection of its own, which holds no trigger of this process. For it `note` puts triggers into the
copy's store itself, which write each key into a table there. They stay silent on the connections that `Watch` watches.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from read_conformance.intents import Signature

from evermatter.stored_rows import (
    REPORT,
    STORE,
    Address,
    Keys,
    Row,
    Rows,
    reader,
    reports,
    tables,
    trigger_statements,
)

from .image import NOTED, Camera, change_journal, changed

_SIDES = ("-wal", "-shm", "-journal")


#: A function of SQLite's own that no statement of the product calls. A watched connection has another one in its place,
#: by which the triggers of `note` tell it from the engine's.
_TELLS = "sqlite_source_id"


class CopySpent(RuntimeError):
    """The copy is no longer what it was before the save, so nothing more can be measured on it."""


class Watch:
    """The keys that this process's writer connections touch, by table. Rolled-back rows count too: they compare equal."""

    def __init__(self) -> None:
        self._keys: dict[str, set[Row]] = {}
        self._lock = threading.Lock()
        # The tables that every writer connection reports on.
        self.covered: frozenset[str] = frozenset()
        self._attached = 0

    def install(self) -> None:
        """Make every writer connection report from its opening on. Call it before the product opens the store."""
        from evermatter.collection_store import connection

        apply = connection._apply_writer_pragmas

        def applied(conn: sqlite3.Connection) -> None:
            apply(conn)
            self.attach(conn)

        connection._apply_writer_pragmas = applied

    def attach(self, conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.create_function(REPORT, -1, self._report)
        conn.create_function(_TELLS, 0, lambda: "")
        for statement in list(trigger_statements(conn)):
            conn.execute(statement)
        found = frozenset(tables(conn))
        with self._lock:
            self.covered = found & self.covered if self._attached else found
            self._attached += 1

    def _report(self, table: str, *key: Any) -> None:
        with self._lock:
            self._keys.setdefault(table, set()).add(key)

    def clear(self) -> None:
        with self._lock:
            self._keys.clear()

    def keys(self) -> dict[str, frozenset[Row]]:
        with self._lock:
            return {table: frozenset(keys) for table, keys in self._keys.items()}


def note(store: Path) -> None:
    """Have the store note the key of each row that a connection touches which no `Watch` watches."""
    with closing(sqlite3.connect(store, isolation_level=None)) as conn:
        found = list(reports(conn))
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(f"CREATE TABLE {NOTED} (key TEXT NOT NULL)")
        for number, (table, holder, operation, keys) in enumerate(found):
            told = " ".join(f"INSERT INTO {NOTED} VALUES (json_array('{table}', {', '.join(f'quote({part})' for part in key)}));"
                            for key in keys)
            conn.execute(f'CREATE TRIGGER {NOTED}_{number} AFTER {operation} ON "{holder}" WHEN {_TELLS}() <> \'\' BEGIN {told} END')
        conn.execute("COMMIT")


class Captured:
    """Reads only the rows and files that each step changes. ``kept`` names a file's copy from before the run."""

    def __init__(self, camera: Camera, store: Path, watch: Watch, kept: Callable[[Path], Path]) -> None:
        self._camera, self._store, self._watch, self._kept = camera, store, watch, kept
        self._signs = camera.signs()
        # The files that this run changed, as last read. One that stands as it was before the run is in its copy.
        self._read: dict[str, Rows] = {}
        for label, sign in self._signs.items():
            path = camera.path(label)
            if path != store and Signature.of(kept(path)) != sign:
                self._read[label] = camera.file(label, path)
        # The rows that the run touched, as they were before their first change.
        self.opening: Rows = {}
        self.before: Rows = {}
        self._held: sqlite3.Connection | None = None
        with closing(reader(store)) as conn:
            self._notes = NOTED in tables(conn)
        self._noted = 0

    def ready(self) -> None:
        """Open the reader whose snapshot is the store before the next step."""
        self._held = reader(self._store)
        self._held.execute("BEGIN")
        self._camera.skip_journal(self._held)  # the first read opens the snapshot
        if self._notes:
            self._noted = self._held.execute(f"SELECT coalesce(max(rowid), 0) FROM {NOTED}").fetchone()[0]
        self._watch.clear()

    def look(self) -> dict[Address, Row | None]:
        """What changed since `ready`, read by key from both sides of it."""
        assert self._held is not None
        self._camera.step += 1
        with closing(self._held) as held, closing(reader(self._store)) as now:
            now.execute("BEGIN")
            was, new = _definitions(held), _definitions(now)
            # A table that the step made or rebuilt has no trigger of its own, so it is read whole.
            whole = {name for name in new if was.get(name) != new[name] or name not in self._watch.covered}
            touched = self._watch.keys()
            for table, keys in self._keys_noted(now).items():
                touched[table] = touched.get(table, frozenset()) | keys
            wanted: dict[str, Keys] = {**touched, **dict.fromkeys(whole - {change_journal()})}
            before = self._camera.read(held, STORE, wanted) | self._camera.journal()
            after = self._camera.read(now, STORE, {**wanted, change_journal(): None})
        signs = self._camera.signs()
        paths = dict(self._camera.files())
        for label in signs.keys() | self._signs.keys():
            if signs.get(label) == self._signs.get(label) or paths.get(label) == self._store:
                continue
            before |= self._read[label] if label in self._read else self._camera.file(label, self._kept(self._camera.path(label)))
            self._read[label] = self._camera.file(label, paths[label]) if label in paths else {}
            after |= self._read[label]
        self._signs = signs
        moved = changed(before, after)
        for address in moved:
            if address in before:
                self.opening.setdefault(address, before[address])
        self.before = before
        return moved


    def _keys_noted(self, conn: sqlite3.Connection) -> dict[str, set[Row]]:
        """The keys that the store noted since `ready`, by table. SQLite reads back what its `quote` wrote."""
        found: dict[str, set[Row]] = {}
        if self._notes:
            for (line,) in conn.execute(f"SELECT DISTINCT key FROM {NOTED} WHERE rowid > ?", (self._noted,)).fetchall():
                table, *parts = json.loads(line)
                found.setdefault(table, set()).add(conn.execute(f"SELECT {', '.join(parts)}").fetchone())
        return found


def _definitions(conn: sqlite3.Connection) -> dict[str, str]:
    found = tables(conn)
    return {name: sql for name, sql in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'") if name in found}


def _fixed(file: Path) -> bool:
    """Whether the file is mounted so that nobody can write it, as a start script does with the large ones."""
    return bool(os.statvfs(file).f_flag & os.ST_RDONLY)


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def settle(store: Path) -> None:
    """Fold the log that the copy came with into its main file, so that dropping the log later drops only a save."""
    conn = sqlite3.connect(store)
    try:
        busy, _, _ = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy:
            raise CopySpent(f"another process has {store.name} open: give this run a copy of its own")
    finally:
        conn.close()


def kept_copy(keep: Path, roots: Sequence[Path]) -> Callable[[Path], Path]:
    """Where `Undo` keeps the copy of a file below one of the ``roots``. A file elsewhere has a name but no copy."""
    def copy(file: Path) -> Path:
        for number, root in enumerate(roots):
            if file.is_relative_to(root):
                return keep / str(number) / file.relative_to(root)
        return keep / "none" / file.name

    return copy


class Undo:
    """Takes a copy back to where it was before a run, or says that it cannot.

    The store goes back by dropping its log: ``__call__`` checks that no write reached the main file, and `prove`
    compares its bytes. The other files below the ``roots`` are copied to ``keep`` once, and each call puts all of them
    back. The product records a file's inode number and change time, which no undo can return, so a run undoes once
    before its first twin too: both then start from files that were just put back. Every process that had the store open
    has ended by then. A file on a read-only mount stays where it is, and only a link to it is kept.
    """

    def __init__(self, roots: Sequence[Path], store: Path, keep: Path) -> None:
        settle(store)
        self._store, self._roots = store, roots
        self._sign, self._digest = Signature.of(store), _digest(store)
        self._own = {store, *(Path(f"{store}{side}") for side in _SIDES)}
        self._folders = {folder for root in roots for folder, _, _ in os.walk(root)}
        copy = kept_copy(keep, roots)
        self._fixed = {file for file in self._files() if not file.is_symlink() and _fixed(file)}
        for file in self._fixed:
            (kept := copy(file)).parent.mkdir(parents=True, exist_ok=True)
            kept.symlink_to(file)
        self._own |= self._fixed
        self._kept = {file: copy(file) for file in self._files()}
        for file, kept in self._kept.items():
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, kept, follow_symlinks=False)

    def _files(self) -> list[Path]:
        found = [Path(folder) / name for root in self._roots for folder, _, names in os.walk(root) for name in names]
        return [file for file in found if file not in self._own]

    @contextmanager
    def blocked(self) -> Iterator[None]:
        """Hold a reader on the settled store, so that no process can copy its log into the main file meanwhile."""
        with closing(reader(self._store)) as conn:
            conn.execute("BEGIN")
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            yield

    def __call__(self) -> None:
        if Signature.of(self._store).parts[0] != self._sign.parts[0]:
            raise CopySpent("a checkpoint wrote the save into the store's main file: take a new copy")
        for side in _SIDES:
            Path(f"{self._store}{side}").unlink(missing_ok=True)
        for file in self._files():
            file.unlink()
        for file, kept in self._kept.items():
            file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(kept, file, follow_symlinks=False)
        for folder in [folder for root in self._roots for folder, _, _ in os.walk(root, topdown=False)]:
            if folder not in self._folders:
                os.rmdir(folder)

    def prove(self) -> None:
        """Compare the main file's bytes with the ones that the run began with."""
        if _digest(self._store) != self._digest:
            raise CopySpent("the store's main file is not the one that the run began with")
