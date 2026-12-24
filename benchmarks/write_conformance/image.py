"""What one twin has stored, read back row by row (`evermatter.stored_rows`) and file by file, and what a step changed in it."""

from __future__ import annotations

import json
import os
import pickle
import re
import sqlite3
from collections.abc import Collection, Iterator, Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from read_conformance.intents import Signature

from evermatter import stored_rows
from evermatter.stored_rows import STORE, Address, Columns, Keys, Row, Rows, reader, tables

from .declared import not_read

FILE = "file"
LINE = "line"
#: The table of `change_capture.note` in the store of a copy. It is no part of what a save stores.
NOTED = "stored_rows_noted"
#: A pickle by its first two bytes and its last one. A random identity in raw bytes can begin with the first of them too.
_PICKLED = re.compile(rb"\x80[\x02-\x05].*\.", re.DOTALL)
_SQLITE = b"SQLite format 3\x00"
_SQLITE_SIDES = ("-wal", "-shm", "-journal")


def _head(path: Path) -> bytes:
    with path.open("rb") as stream:
        return stream.read(len(_SQLITE))


class Camera:
    """Reads one twin's vault and state. ``places`` maps a name to a directory; ``store`` is the vault's store."""

    def __init__(self, places: Mapping[str, Path], store: Path) -> None:
        self._places = dict(places)
        self._store = store
        self.columns: Columns = {}
        self.append_only: frozenset[str] = frozenset()
        # The number of the step whose change is read next; the opening state is step 0.
        self.step = 0
        self._journal_end = 0
        self._journal: dict[str, int] = {}

    def files(self, places: Collection[str] | None = None) -> Iterator[tuple[str, Path]]:
        """Every file that is read, by its name in the report. Only of these ``places``, if any are named."""
        for place, root in sorted(self._places.items()):
            if places is not None and place not in places:
                continue
            for directory, _, names in os.walk(root):
                for name in sorted(names):
                    path = Path(directory) / name
                    label = f"{place}:{path.relative_to(root).as_posix()}"
                    if not name.endswith(_SQLITE_SIDES) and not_read(label) is None:
                        yield label, path

    def path(self, label: str) -> Path:
        """Where the file that a report calls ``label`` is, or was."""
        place, _, name = label.partition(":")
        return self._places[place] / name

    def signs(self, places: Collection[str] | None = None) -> dict[str, Signature]:
        """What moves when a file is written, for each file by name. Only of these ``places``, if any are named."""
        return {label: Signature.of(path) for label, path in self.files(places)}

    def shoot(self) -> Rows:
        """Everything that is stored now."""
        rows: Rows = {}
        for label, path in self.files():
            rows.update(self._database(STORE, path) if path == self._store else self.file(label, path))
        return rows

    def file(self, label: str, path: Path) -> Rows:
        """One file's content under the name ``label``: a database's rows, a journal's lines, or the bytes."""
        try:
            # A database is read through SQLite alone, so that only its first bytes matter here.
            content = path.read_bytes() if path.suffix != ".sqlite" else _head(path)
        except FileNotFoundError:
            return {}  # not there before the step, or a temporary file that its writer has just renamed
        if content.startswith(_SQLITE):
            return self._database(label, path)
        if path.suffix == ".jsonl":
            self.columns[label, LINE] = (LINE,)
            lines = content.decode("utf-8").splitlines()
            return {Address(label, LINE, (number,)): (line,) for number, line in enumerate(lines)}
        place, _, name = label.partition(":")
        self.columns[place, FILE] = ("bytes",)
        return {Address(place, FILE, (name,)): (content,)}

    def _database(self, sink: str, path: Path) -> Rows:
        with closing(reader(path)) as conn:
            conn.execute("BEGIN")
            return self.read(conn, sink, dict.fromkeys(tables(conn)))

    def read(self, conn: sqlite3.Connection, sink: str, wanted: Mapping[str, Keys]) -> Rows:
        """The rows of the ``wanted`` tables that this connection sees: all of a table, or only the given keys."""
        journal = sink == STORE and change_journal() in wanted
        rows, columns = stored_rows.read(conn, sink, {
            name: keys for name, keys in wanted.items() if name not in (change_journal(), NOTED)})
        self.columns.update(columns)
        if journal and change_journal() in tables(conn):
            self.columns[sink, change_journal()] = ("step",)
            rows.update(self._journalled(conn, change_journal()))
        if sink == STORE:
            self.append_only = frozenset(
                table for (table,) in conn.execute(
                    "SELECT tbl_name FROM sqlite_master WHERE type = 'trigger' "
                    "AND sql LIKE '%BEFORE DELETE%' AND sql LIKE '%RAISE(%'")
            )
        return rows

    def skip_journal(self, conn: sqlite3.Connection) -> None:
        """Take the change journal as read up to here, for a caller that reads only what a save changes."""
        self._journal_end = conn.execute(f'SELECT coalesce(max(seq), 0) FROM "{change_journal()}"').fetchone()[0]

    def _journalled(self, conn: sqlite3.Connection, table: str) -> Rows:
        """The change journal as the last step that named each path in it.

        A cached reader learns from this journal that a page moved, so a write must name its page there. How many
        rows it takes, and the random stamp in each, are the writer's own affair.
        """
        for seq, path in conn.execute(f'SELECT seq, path FROM "{table}" WHERE seq > ? ORDER BY seq', (self._journal_end,)):
            self._journal_end = seq
            self._journal[path] = self.step
        return self.journal()

    def journal(self) -> Rows:
        """The change journal as it was last read."""
        return {Address(STORE, change_journal(), (path,)): (step,) for path, step in self._journal.items()}


def change_journal() -> str:
    from evermatter import lexstore

    return lexstore.CHANGE_JOURNAL


class Whole:
    """Reads everything around each step, which a fixture vault is small enough for."""

    def __init__(self, camera: Camera) -> None:
        self._camera = camera
        self.before = self.opening = camera.shoot()

    def ready(self) -> None:
        """Take what is stored now as the state before the next step."""

    def look(self) -> dict[Address, Row | None]:
        """What changed since the last look."""
        self._camera.step += 1
        before, self.before = self.before, self._camera.shoot()
        return changed(before, self.before)


def changed(before: Rows, after: Rows) -> dict[Address, Row | None]:
    """The rows that a step added or altered, with their new values, and the ones it removed, as None."""
    found: dict[Address, Row | None] = {
        address: row for address, row in after.items() if before.get(address) != row
    }
    found.update({address: None for address in before.keys() - after.keys()})
    return found


def fields(columns: tuple[str, ...], row: Row) -> dict[str, Any]:
    """A row as its named values. A journal's JSON line is opened, so that one field of it can be declared."""
    if columns != (LINE,):
        return dict(zip(columns, row, strict=True))
    return dict(_leaves(json.loads(row[0]), ""))


def taken_apart(values: dict[str, Any], *, is_file: bool) -> dict[str, Any]:
    """The values with each pickled one taken apart, the bytes of a JSON file, and what a view's turn notes of itself,
    so that one field can be declared."""
    found: dict[str, Any] = {}
    for name, value in values.items():
        held = value
        if isinstance(value, bytes) and _PICKLED.fullmatch(value):
            held = pickle.loads(value)
        elif value and name == "install_json" or is_file and isinstance(value, bytes) and value.startswith(b"{"):
            held = json.loads(value)
        found.update(_leaves(held, name))
    return found


def _leaves(value: Any, path: str) -> Iterator[tuple[str, Any]]:
    if isinstance(value, (dict, list)) and value:
        for name, item in value.items() if isinstance(value, dict) else enumerate(value):
            yield from _leaves(item, f"{path}.{name}" if path else str(name))
    else:
        yield path, value
