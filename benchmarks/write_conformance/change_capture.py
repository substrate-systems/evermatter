"""What one save changes in a copy of a real store, read without imaging the store, and the way back to the copy.

A real store is too large to read whole around each save. Here every writer connection reports the key of each row
that it touches, through TEMP triggers that live and die with the connection. A reader opened before the save and
held open still sees the state before it, and a reader opened after it sees the state after it, so the changed rows
are read by key from both. The reader of one step stays open as the state before the next one, so that a row which the
store's own thread writes between two steps is read with the step after it and is never lost. Every other file that moved
is read whole, a database table by table. The saves stay in the
write-ahead log: no connection copies it into the main file, because the automatic checkpoint is off and the held reader
blocks every other one. Dropping the log is then the whole undo of the store, and `Undo` proves by the main file's hash
that nothing got through.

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
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from read_conformance.intents import Signature

from evermatter import lexstore
from evermatter.stored_rows import (
    REPORT,
    STORE,
    SURROGATES,
    Address,
    Columns,
    Keys,
    Row,
    Rows,
    key_columns,
    moves_by_itself,
    reader,
    reports,
    tables,
    trigger_statements,
)

from .image import NOTED, Camera, Tables, change_journal, changed
from .parts import told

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

    def take(self) -> dict[str, frozenset[Row]]:
        """The keys since the last call, which begins anew with this one. No key that is reported meanwhile gets lost."""
        with self._lock:
            keys, self._keys = self._keys, {}
        return {table: frozenset(found) for table, found in keys.items()}

    def keys(self) -> dict[str, frozenset[Row]]:
        with self._lock:
            return {table: frozenset(keys) for table, keys in self._keys.items()}


def _literal(value: str) -> str:
    """The SQL that writes ``value`` as SQL. SQLite's own `quote` ends a text at its first NUL, with which some keys begin."""
    return f"CASE typeof({value}) WHEN 'text' THEN 'CAST(x''' || hex({value}) || ''' AS TEXT)' ELSE quote({value}) END"


def note(store: Path) -> None:
    """Have the store note the key of each row that a connection touches which no `Watch` watches."""
    with closing(sqlite3.connect(store, isolation_level=None)) as conn:
        found = list(reports(conn))
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(f"CREATE TABLE {NOTED} (key TEXT NOT NULL)")
        for number, (table, holder, operation, keys) in enumerate(found):
            told = " ".join(f"INSERT INTO {NOTED} VALUES (json_array('{table}', {', '.join(map(_literal, key))}));"
                            for key in keys)
            conn.execute(f'CREATE TRIGGER {NOTED}_{number} AFTER {operation} ON "{holder}" WHEN {_TELLS}() <> \'\' BEGIN {told} END')
        conn.execute("COMMIT")


class Captured:
    """Reads only the rows and files that each step changes. ``kept`` names a file's copy from before the run."""

    def __init__(self, camera: Camera, store: Path, watch: Watch, kept: Callable[[Path], Path]) -> None:
        self._camera, self._store, self._watch, self._kept = camera, store, watch, kept
        self._signs = camera.signs()
        # The files that this run changed, as last read. One that stands as it was before the run is in its copy.
        self._read: dict[str, Tables] = {}
        for label, sign in self._signs.items():
            path = camera.path(label)
            if path != store and Signature.of(kept(path)) != sign:
                self._read[label] = camera.by_table(label, path)
        # The rows that the run touched, as they were before their first change. One that the run made itself is none of them.
        self.opening: Rows = {}
        self._touched: set[Address] = set()
        self.before: Rows = {}
        self._held: sqlite3.Connection | None = None
        with closing(reader(store)) as conn:
            self._notes = NOTED in tables(conn)
        self._noted = 0
        # The keys that were reported while the last look read: a write of that moment may be in the next snapshot only.
        self._late: dict[str, frozenset[Row]] = {}

    def ready(self) -> None:
        """Open the reader whose snapshot is the store before the first step. Each later step begins where the look
        before it read, so what the store's own thread writes between two steps belongs to the second of them."""
        if self._held is not None:
            return
        self._held = self._opened()
        self._camera.skip_journal(self._held)
        self._watch.clear()

    def _opened(self) -> sqlite3.Connection:
        conn = reader(self._store)
        conn.execute("BEGIN")
        _definitions(conn)  # the first read opens the snapshot
        if self._notes:
            self._noted = conn.execute(f"SELECT coalesce(max(rowid), 0) FROM {NOTED}").fetchone()[0]
        return conn

    def close(self) -> None:
        """Let go of the reader that the last look left open."""
        if self._held is not None:
            self._held.close()
            self._held = None

    def look(self) -> dict[Address, Row | None]:
        """What changed since the last look, or since `ready` before the first one, read by key from both sides of it."""
        assert self._held is not None
        self._camera.step += 1
        noted = self._noted
        with closing(self._held) as held:
            now = self._held = self._opened()
            was, new = _definitions(held), _definitions(now)
            # A table that the step made or rebuilt has no trigger of its own, so it is read whole.
            whole = {name for name in new if was.get(name) != new[name] or name not in self._watch.covered}
            # Taken after the snapshot is open: a key that is reported from here on is read again at the next look.
            fresh = self._watch.take()
            touched = {table: fresh.get(table, frozenset()) | self._late.get(table, frozenset()) for table in fresh.keys() | self._late.keys()}
            self._late = fresh
            for table, keys in self._keys_noted(now, noted).items():
                touched[table] = touched.get(table, frozenset()) | keys
            for table, keys in _renamed(held, now, touched).items():
                touched[table] = touched.get(table, frozenset()) | keys
            wanted: dict[str, Keys] = {**touched, **dict.fromkeys(whole - {change_journal()})}
            before = self._camera.read(held, STORE, wanted) | self._camera.journal()
            after = self._camera.read(now, STORE, {**wanted, change_journal(): None})
        signs = self._camera.signs()
        for label in signs.keys() | self._signs.keys():
            if signs.get(label) == self._signs.get(label) or (path := self._camera.path(label)) == self._store:
                continue
            earlier = self._read[label] if label in self._read else self._camera.by_table(label, self._kept(path))
            self._read[label] = later = self._camera.by_table(label, path) if label in signs else {}
            for table in earlier.keys() | later.keys():
                gone, here = earlier.get(table, {}), later.get(table, {})
                if gone != here:
                    before.update((Address(*table, key), row) for key, row in gone.items() if here.get(key) != row)
                    after.update((Address(*table, key), row) for key, row in here.items() if gone.get(key) != row)
        self._signs = signs
        moved = changed(before, after)
        for address in moved:
            if address in before and address not in self._touched:
                self.opening[address] = before[address]
        self._touched.update(moved)
        self.before = before
        return moved

    def _keys_noted(self, conn: sqlite3.Connection, since: int) -> dict[str, set[Row]]:
        """The keys that the store noted after the note ``since``, by table. SQLite reads back what `_literal` wrote."""
        found: dict[str, set[Row]] = {}
        if self._notes:
            for (line,) in conn.execute(f"SELECT DISTINCT key FROM {NOTED} WHERE rowid > ?", (since,)).fetchall():
                table, *parts = json.loads(line)
                found.setdefault(table, set()).add(conn.execute(f"SELECT {', '.join(parts)}").fetchone())
        return found


class Recorded:
    """What a run has recorded of a copy, which says whether the capture missed a change.

    Each change has to start from the row that the last one of the same row left. With ``images`` it also has to start from a
    whole image that is taken now, and all changes together have to give a second one, which `end` takes. So a change that
    no look saw shows at the next change of its row, or at the end. Only one that was also taken back unseen stays unknown.
    A row that a timer writes by itself is never called missed: it also moves between two steps, where nobody looks.
    `apart` says of each missed row what it is and which of its values moved unseen.
    """

    def __init__(self, images: Camera | None = None) -> None:
        self._images = images
        self._opening: Rows = images.shoot() if images else {}
        self._rows: dict[Address, Row | None] = {}
        # Each missed row as it was recorded and as it was found.
        self._unseen: dict[Address, tuple[Row | None, Row | None]] = {}

    def add(self, moved: dict[Address, Row | None], before: Rows) -> tuple[dict[Address, Row | None], list[Address]]:
        """The change as it is kept (`parts.told`), and the rows of it that were not as they had been recorded."""
        was = {address: self._rows.get(address, before.get(address)) for address in moved}
        missed = [address for address, row in was.items()
                  if (row != before.get(address) or not self._opened_with(address, row)) and not moves_by_itself(address)]
        for address in missed:
            recorded = was[address] if address in self._rows or self._images is None else self._opening.get(address)
            self._unseen[address] = (recorded, before.get(address))
        self._rows.update(moved)
        return told(moved, was), missed

    def apart(self, address: Address, columns: Columns) -> str:
        """What the missed row at ``address`` is, and the names of its values that moved without a look: enough to judge
        the miss by, and nothing of what the row holds but its kind."""
        recorded, found = self._unseen[address]
        names = columns.get((address.sink, address.table), ())
        kinds = {row[names.index("kind")] for row in (recorded, found) if row is not None and "kind" in names}
        what = f"a row of the kind {' and '.join(sorted(map(str, kinds)))}" if kinds else "a row"
        if recorded is None or found is None:
            return f"{what}, which was {'recorded' if found is None else 'found'} and not {'found' if found is None else 'recorded'}"
        moved = [name for name, one, other in zip(names, recorded, found, strict=False) if one != other]
        return f"{what}, whose {', '.join(moved) or 'values'} moved"

    def _opened_with(self, address: Address, row: Row | None) -> bool:
        # The capture begins the journal anew at its first step, so that it has none of its opening.
        return (self._images is None or address in self._rows or address.table == change_journal()
                or self._opening.get(address) == row)

    def end(self) -> list[Address]:
        """The rows of the store and the files that are not as the opening and the changes since say."""
        if self._images is None:
            return []
        self._images.step = 1  # the journal's paths that a step named, whichever it was
        named = {address: (1,) for address in self._rows if address.table == change_journal()}
        rows = {address: row for address, row in {**self._opening, **self._rows, **named}.items() if row is not None}
        shot = self._images.shoot()
        # The journal keeps its newest rows alone. Once it has dropped one since the opening, a path that a step
        # named and that it lacks, or knows from the opening alone, says nothing.
        cut = {address for address in named if shot.get(address) != (1,)} if self._images.journal_cut else ()
        missed = [address for address in changed(rows, shot) if address not in cut and not moves_by_itself(address)]
        self._unseen.update((address, (rows.get(address), shot.get(address))) for address in missed)
        return missed


def _renamed(held: sqlite3.Connection, now: sqlite3.Connection, touched: Mapping[str, Collection[Row]]) -> dict[str, set[Row]]:
    """The keys of the rows that refer to a row whose name the step changed, by table.

    An address names such a row by that name (`stored_rows.SURROGATES`). So it moves although no statement touched the row, as
    each name of a page does when the page goes to another place. A full-text row is named by the row whose number it has.
    """
    found: dict[str, set[Row]] = {}
    kinds = tables(now)
    for surrogate in SURROGATES:
        if surrogate.table not in touched or surrogate.table not in tables(held):
            continue
        by = " AND ".join(f'"{name}" IS ?' for name in key_columns(now, surrogate.table)[1])
        named = f'SELECT "{surrogate.column}", {", ".join(surrogate.natural)} FROM "{surrogate.table}" WHERE {by}'
        rows = [(held.execute(named, key).fetchone(), now.execute(named, key).fetchone()) for key in touched[surrogate.table]]
        moved = json.dumps([old[0] for old, new in rows if old and new and old != new])
        if moved == "[]":
            continue
        for table in (name for name, kind in kinds.items() if kind == "table"):
            columns, declared = key_columns(now, table)
            key = ", ".join(f'"{name}"' for name in declared) or "rowid"
            for column in columns:
                if any(fnmatchcase(f"{table}.{column}", pattern) for pattern in surrogate.referrers):
                    query = f'SELECT {key} FROM "{table}" WHERE "{column}" IN (SELECT value FROM json_each(?))'
                    for conn in (held, now):
                        if table in tables(conn):
                            found.setdefault(table, set()).update(conn.execute(query, (moved,)))
    for index, parent in lexstore.FULLTEXT_PARENT_TABLES.items():
        if parent not in touched or not {index, parent} <= kinds.keys() & tables(held).keys():
            continue
        columns, declared = key_columns(now, parent)
        by = " AND ".join(f'"{name}" IS ?' for name in declared) or "rowid IS ?"
        numbered = f'SELECT rowid FROM "{parent}" WHERE {by}'
        chosen = ", ".join(f'"{name}"' for name in declared or columns)
        named = f'SELECT {chosen} FROM "{parent}" WHERE rowid = ?'
        numbers = {number for conn in (held, now) for key in touched[parent] for number in conn.execute(numbered, key)}
        moved = {number for number in numbers if held.execute(named, number).fetchone() != now.execute(named, number).fetchone()}
        if moved:
            found.setdefault(index, set()).update(moved)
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
