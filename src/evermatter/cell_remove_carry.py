"""Copy an account's state to a fresh place without one item (OpenSpec remove-item-from-cloud-cell, task 2).

`examine` reads the old state and changes nothing: it says what would be carried, what stays behind, what goes, every
carried place that still names the item, and every reason not to run. `carry` refuses on any of those, and otherwise
writes the new state. The old state must be at rest: no program may write to it, and no SQLite log may wait.

The caller says what goes. A place that names the item and that the caller did not list as going or staying is a
refusal, so nothing of the item is carried unseen, and nothing else is dropped unseen. Two kinds of text are not
searched unless the caller says `owners_files`: the body of a page or file of the owner, and a sealed bundle, which nobody
can look into. The plan reads the first itself (task 3), then asks for that search too, so that no page is missed.

Databases of the service are copied row by row, because a free page of the old file can still hold a deleted row. Each
value is written once, in its final form, so no byte of the item ever reaches the new disk. Every other file is copied
byte for byte, a database that a person sent too. Derived tables of the store start empty, and the first owner pass of
the new cell fills them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

from . import (
    cloud_import,
    kbdir,
    layout,
    reserved_paths,
    state_families,
    trash_metadata,
    unicode_forms,
)
from .cell_remove_phrases import Phrases, readings
from .cli_ops import OpError
from .collection_store import schema, table_copy
from .collection_store.connection import STORE_FILENAME
from .collection_store.table_copy import quoted as _quoted
from .state_families import Fate, Tree
from .vault_store import mode, redacted_log, sensitivity_lineage, store_guard

_SQLITE_MAGIC = b"SQLite format 3\x00"
_CHUNK = 8 * 1024 * 1024
#: Room for a phrase of eight words with every character escaped.
_PHRASE_BYTES = 8 * 1024
#: The page's own text in the store, which the plan searches together with the file.
# nosemgrep: ep-word-set -- column names that the store schema fixes.
PAGE_TEXT = frozenset({("store_pages", "body"), ("store_pages", "frontmatter_json")})
#: Append-only rows that an emptied import collection may lose. Every other append-only row is part of a history.
# nosemgrep: ep-word-set -- a table name that the store schema fixes.
_LOSABLE_LOGS = frozenset({"import_members"})


@dataclass(frozen=True, slots=True)
class Folders:
    """Where one account's state lies. `host` is the home of the service's account, `init` the records of cell-init."""

    vault: Path
    state: Path
    host: Path | None = None
    init: Path | None = None

    def trees(self) -> Iterator[tuple[Tree, Path]]:
        for tree, path in ((Tree.VAULT, self.vault), (Tree.STATE, self.state), (Tree.HOST, self.host),
                           (Tree.INIT, self.init)):
            if path is not None:
                yield tree, path


@dataclass(frozen=True, slots=True, order=True)
class Place:
    """A file, or one row of a database file. `row` is the JSON list of the row's key, as `examine` writes it."""

    tree: Tree
    path: str
    table: str = ""
    row: str = ""


@dataclass(frozen=True, slots=True)
class Removal:
    """The set of the item and what the owner answered."""

    #: The vault path of every file that goes: pages, sidecars, exclusive originals, history entries, Trash copies.
    pages: frozenset[str]
    #: Other text that names the item, such as earlier paths. A longer one is found by its phrases too.
    names: frozenset[str] = frozenset()
    #: The phrases of the item's own text, as the plan searched them.
    phrases: Phrases | None = None
    #: The ids of the item's pages.
    identities: frozenset[str] = frozenset()
    #: Other files and rows that go.
    going: frozenset[Place] = frozenset()
    #: Places that may keep naming the item.
    stays: frozenset[Place] = frozenset()
    #: The exact new bytes of a file that stays without the item's entries.
    changed: Mapping[Place, bytes] = field(default_factory=lambda: MappingProxyType({}))
    #: The new values of a row that stays, by column, such as the sum of a group that loses a face.
    rows: Mapping[Place, Mapping[str, object]] = field(default_factory=lambda: MappingProxyType({}))
    #: Whole rows that only the new state has, each with an id that no row had, such as the release of a stored video.
    added: Mapping[Place, Mapping[str, object]] = field(default_factory=lambda: MappingProxyType({}))


class Code(StrEnum):
    """Why a carry does not run. The places that it applies to come with each one."""

    FOLDER_MISSING = "FOLDER_MISSING"
    NOT_FOUND = "NOT_FOUND"
    UNKNOWN_FILE = "UNKNOWN_FILE"
    UNKNOWN_TABLE = "UNKNOWN_TABLE"
    OLDER_STORE = "OLDER_STORE"
    LINK = "LINK"
    UNREADABLE = "UNREADABLE"
    LOG_WAITS = "LOG_WAITS"
    WORK_WAITS = "WORK_WAITS"
    STORE_SCHEMA = "STORE_SCHEMA"
    TIED_ROW = "TIED_ROW"
    HISTORY_ROW = "HISTORY_ROW"
    CANNOT_CHANGE = "CANNOT_CHANGE"
    NAMES_ITEM = "NAMES_ITEM"
    TARGET_NOT_EMPTY = "TARGET_NOT_EMPTY"
    COPY_DIFFERS = "COPY_DIFFERS"


#: What to do about each code.
REMEDY: Mapping[Code, str] = MappingProxyType({
    Code.FOLDER_MISSING: "Name a folder that exists.",
    Code.NOT_FOUND: "Name only files and rows that exist. The list does not fit this account's state.",
    Code.UNKNOWN_FILE: "Register the file's family in state_families, with whether it can be built again.",
    Code.UNKNOWN_TABLE: "Register the table in vault_store.store_guard. Outside the store, a virtual table needs "
                        "a rule of its own.",
    Code.OLDER_STORE: "Retire the older store first. It is a whole copy and can hold the item.",
    Code.LINK: "Replace the link or special file by a plain file, or remove it.",
    Code.UNREADABLE: "Make the file readable. A damaged database needs a repair first.",
    Code.LOG_WAITS: "Start and stop the service once, so that SQLite writes its log into the database.",
    Code.WORK_WAITS: "Let the service finish its derivation queue, then stop it.",
    Code.STORE_SCHEMA: "Start the service of this release once, so that it brings the store to this release's schema.",
    Code.TIED_ROW: "Something that stays depends on this row. List the dependent row too, or change what depends on it.",
    Code.HISTORY_ROW: "This row is part of a history that cannot lose a row. List it as staying, or refuse the removal.",
    Code.CANNOT_CHANGE: "Only a text file without a relations block can get new bytes. Leave the binary or the database as it is.",
    Code.NAMES_ITEM: "This place still names the item. List it as going, as changed or as staying.",
    Code.TARGET_NOT_EMPTY: "Carry into empty folders.",
    Code.COPY_DIFFERS: "The copy is damaged. Discard the new folders and carry again.",
})


class CarryRefused(RuntimeError):
    """The carry did not run, or its result must be discarded. `blockers` gives the places for each code."""

    def __init__(self, blockers: Mapping[Code, Iterable[Place]]) -> None:
        self.blockers = {code: tuple(sorted(places)) for code, places in blockers.items()}
        super().__init__("; ".join(
            f"{code.value} ({len(places)}): {REMEDY[code]}" for code, places in self.blockers.items()
        ))


@dataclass(slots=True)
class Examined:
    """What a carry of this state would do."""

    carried: list[Place] = field(default_factory=list)
    #: Files that the new cell builds again.
    left: list[Place] = field(default_factory=list)
    #: The files and rows that go.
    gone: list[Place] = field(default_factory=list)
    #: The carried places that name the item and that the caller answered with "stays".
    named: list[Place] = field(default_factory=list)
    #: Carried files that look like a database and whose rows nobody can read. Only their raw bytes were searched.
    unsearched: list[Place] = field(default_factory=list)
    #: The rows of the change log that get a token.
    redacted: int = 0
    #: How many names of the item the store keeps, so that what still refers to it keeps its sensitivity classes.
    kept_names: int = 0
    #: What the search looked for.
    names: Names | None = None
    blockers: dict[Code, list[Place]] = field(default_factory=dict)

    def block(self, code: Code, *places: Place) -> None:
        self.blockers.setdefault(code, []).extend(places)


# ------------------------------------------------------------------------------------------------------ naming the item


class Names:
    """Finds the item's paths, ids, digests and phrases in text, however a program wrote them."""

    def __init__(self, paths: Iterable[str], texts: Iterable[str], phrases: Phrases | None = None) -> None:
        texts = [text for text in texts if text.strip()]
        #: What the search was made from, so that a second run can make it again.
        self.paths, self.texts, self.phrases = tuple(paths), tuple(texts), phrases
        self._phrases = [each for each in (phrases, Phrases(texts)) if each is not None and len(each)]
        forms: set[str] = set(map(_folded, texts))
        #: A path with its ending is the same name as the one without it, which a lookup key and a link use.
        self._plain: dict[str, str] = {}
        for path in self.paths:
            below = _below_managed_root(path)
            forms.add(_folded(below))
            bare, dot, _ = below.rpartition(".")
            # Without a folder the name alone could be any word.
            if dot and "/" in bare:
                forms.add(_folded(bare) + "\x00")
                self._plain[_folded(below)] = _folded(bare)
        #: A passage of this many bytes holds each name and each phrase whole, also where a program escaped it twice.
        self.reach = 12 * max(map(len, forms), default=0) + (_PHRASE_BYTES if self._phrases else 0)
        pattern = "|".join(
            re.escape(form[:-1]) + r"(?=[\"'#|\\\]),>&<\x00\n\r]|$)" if form.endswith("\x00") else re.escape(form)
            for form in sorted(forms, key=lambda form: (-len(form), form))
        )
        self._pattern = re.compile(pattern) if pattern else None

    def found_in(self, value: object) -> bool:
        if isinstance(value, bytes):
            value = value.decode("utf-8", "ignore")
        if not isinstance(value, str) or self._pattern is None and not self._phrases:
            return False
        return any(
            self._pattern is not None and self._pattern.search(_folded(text)) is not None
            or any(phrases.find(text) for phrases in self._phrases)
            for text in readings(value)
        )

    def matches(self, text: str) -> tuple[str, ...]:
        """The names of the item that `text` holds, each once, as they are compared. A phrase is no name."""
        if self._pattern is None:
            return ()
        return tuple(dict.fromkeys(match[0] for each in readings(text) for match in self._pattern.finditer(_folded(each))))

    def forms(self, value: object) -> frozenset[str]:
        """Every name and phrase of the item that `value` holds, each by one word that stays the same between two runs."""
        if not self.found_in(value):
            return frozenset()
        text = value.decode("utf-8", "ignore") if isinstance(value, bytes) else str(value)
        found = {self._plain.get(name, name) for name in self.matches(text)}
        for at, phrases in enumerate(self._phrases):
            for each in readings(text):
                if hit := phrases.find(each):
                    found.update(f"{at}:{number}" for number in hit.phrases)
        return frozenset(found)

    def found_in_file(self, path: Path) -> bool:
        return any(self.found_in(piece) for piece in self._pieces(path))

    def forms_in_file(self, path: Path) -> frozenset[str]:
        return frozenset().union(*map(self.forms, self._pieces(path)))

    def _pieces(self, path: Path) -> Iterator[bytes]:
        """The file in pieces that overlap by more than the longest name or phrase, so none is cut in both pieces."""
        with path.open("rb") as stream:
            before = b""
            while piece := stream.read(_CHUNK):
                yield before + piece
                before = (before + piece)[-self.reach:] if self.reach else b""


def _folded(text: str) -> str:
    return (text if text.isascii() else unicode_forms.normalize("NFKC", text)).casefold()


def _below_managed_root(path: str) -> str:
    prefix = kbdir.managed_join("x")[:-1]
    return path[len(prefix):] if prefix and path.casefold().startswith(prefix.casefold()) else path


# ------------------------------------------------------------------------------------------------------------ databases


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def at_rest(path: Path) -> str:
    """A database that nobody writes, opened without a lock file, so that a read-only volume serves it."""
    return f"{path.resolve().as_uri()}?immutable=1"


def is_database(path: Path) -> bool:
    with path.open("rb") as stream:
        return stream.read(len(_SQLITE_MAGIC)) == _SQLITE_MAGIC


class _Source:
    """One old database, attached as `live`, with the SQL that says which of its rows go."""

    def __init__(self, conn: sqlite3.Connection, place: Place, removal: Removal, *, store: bool) -> None:
        self._conn, self._place, self.store = conn, place, store
        self._dropped: dict[str, str] = {}
        conn.execute("CREATE TEMP TABLE gone_page(path TEXT PRIMARY KEY) WITHOUT ROWID")
        conn.execute("CREATE TEMP TABLE gone_row(tbl TEXT, key TEXT, PRIMARY KEY(tbl, key)) WITHOUT ROWID")
        conn.executemany("INSERT INTO temp.gone_page VALUES (?)", [(path,) for path in removal.pages])
        self.listed = {each for each in removal.going if (each.tree, each.path) == (place.tree, place.path) and each.table}
        conn.executemany("INSERT INTO temp.gone_row VALUES (?, ?)", [(each.table, each.row) for each in self.listed])
        kinds = conn.execute("SELECT name, type FROM pragma_table_list WHERE schema = 'live'").fetchall()
        #: The rows that stay with new values.
        self.renewed = {each: values for each, values in removal.rows.items()
                        if (each.tree, each.path) == (place.tree, place.path)}
        #: The rows that only the new state has.
        self.added = {each: values for each, values in removal.added.items()
                      if (each.tree, each.path) == (place.tree, place.path)}
        self.virtual = {name for name, kind in kinds if kind == "virtual"}
        shadows = {name for name, kind in kinds if kind == "shadow"}
        #: Every table with its DDL, in the order in which it was made.
        self.tables = {
            name: sql for name, sql in conn.execute(
                "SELECT name, sql FROM live.sqlite_master WHERE type = 'table' AND sql IS NOT NULL "
                "AND substr(name, 1, 7) <> 'sqlite_' ORDER BY rowid"
            ) if name not in shadows
        }

    def place(self, table: str, row: str) -> Place:
        return Place(self._place.tree, self._place.path, table, row)

    def derived(self, table: str) -> bool:
        entry = store_guard.REGISTRY.get(table) if self.store else None
        return entry is not None and entry.derived

    def copied(self) -> list[str]:
        """The tables whose rows are carried."""
        return [name for name in self.tables if name not in self.virtual and not self.derived(name)]

    def columns(self, table: str) -> list[tuple[str, str, int]]:
        return table_copy.columns(self._conn, table)

    def row_key(self, table: str) -> str:
        """The SQL of a row's key as a JSON list: its row id, or its primary key when it has no row id."""
        if not table_copy.without_rowid(self._conn, table):
            return "json_array(rowid)"
        keyed = sorted((pk, name) for name, _type, pk in self.columns(table) if pk)
        parts = (f"CASE typeof({_quoted(name)}) WHEN 'blob' THEN hex({_quoted(name)}) ELSE {_quoted(name)} END"
                 for _pk, name in keyed)
        return f"json_array({', '.join(parts)})"

    def dropped(self, table: str) -> str:
        """The SQL that is 1 for a row that goes, and 0 for every other row, also where a column is null."""
        if table not in self._dropped:
            tests = []
            entry = store_guard.REGISTRY.get(table) if self.store else None
            for column in entry.pages if entry is not None else ():
                tests.append(f"{_quoted(column)} IN (SELECT path FROM temp.gone_page)")
            if entry is not None and entry.part_of:
                parent, key = self._conn.execute(
                    "SELECT \"table\", \"to\" FROM pragma_foreign_key_list(?, 'live') WHERE \"from\" = ?",
                    (table, entry.part_of),
                ).fetchone()
                tests.append(f"{_quoted(entry.part_of)} IN (SELECT {_quoted(key)} FROM live.{_quoted(parent)} "
                             f"WHERE {self.dropped(parent)})")
            if any(each.table == table for each in self.listed):
                tests.append(f"{self.row_key(table)} IN (SELECT key FROM temp.gone_row WHERE tbl = {_text(table)})")
            self._dropped[table] = f"COALESCE({' OR '.join(tests)}, 0)" if tests else "0"
        return self._dropped[table]

    def gone(self, table: str) -> list[Place]:
        if self.dropped(table) == "0":
            return []
        return [self.place(table, row) for (row,) in self._conn.execute(
            f"SELECT {self.row_key(table)} FROM live.{_quoted(table)} WHERE {self.dropped(table)}"
        )]

    def absent(self) -> list[Place]:
        """The rows that should get new values and are not among the rows that stay, and new rows without a table."""
        return [each for each in self.added if each.table not in self.tables] + [
            each for each in self.renewed if each.table not in self.tables or self._conn.execute(
                f"SELECT 1 FROM live.{_quoted(each.table)} WHERE {self.row_key(each.table)} = ? "
                f"AND NOT {self.dropped(each.table)}", (each.row,)).fetchone() is None]

    def new_values(self) -> dict[str, dict[str, str]]:
        """The SQL of each column of `renewed`. The values stand in temporary tables, which are in memory, so the copy
        takes them in its one insert, and the old value never reaches the new disk."""
        found: dict[str, dict[str, str]] = {}
        for at, (table, column) in enumerate(sorted({
                (place.table, column) for place, values in self.renewed.items() for column in values})):
            held = f"temp.renewed_{at}"
            self._conn.execute(f"CREATE TEMP TABLE renewed_{at}(renewed_key TEXT PRIMARY KEY, renewed_value) WITHOUT ROWID")
            self._conn.executemany(f"INSERT INTO {held} VALUES (?, ?)", [
                (place.row, values[column]) for place, values in self.renewed.items()
                if place.table == table and column in values])
            row = f"{self.row_key(table)}"
            found.setdefault(table, {})[column] = (
                f"CASE WHEN {row} IN (SELECT renewed_key FROM {held}) THEN "
                f"(SELECT renewed_value FROM {held} WHERE renewed_key = {row}) ELSE {_quoted(column)} END")
        return found

    def tied(self, table: str) -> list[Place]:
        """The rows that stay and whose foreign key names a row that goes."""
        keys: dict[int, tuple[str, list[tuple[str, str | None]]]] = {}
        for number, parent, column, key in self._conn.execute(
            "SELECT id, \"table\", \"from\", \"to\" FROM pragma_foreign_key_list(?, 'live') ORDER BY id, seq", (table,)
        ):
            keys.setdefault(number, (parent, []))[1].append((column, key))
        found: list[Place] = []
        for parent, pairs in keys.values():
            if parent not in self.tables or self.dropped(parent) == "0":
                continue
            primary = [name for _pk, name in sorted((pk, name) for name, _type, pk in self.columns(parent) if pk)]
            mine = ", ".join(_quoted(column) for column, _key in pairs)
            theirs = ", ".join(_quoted(key or primary[at]) for at, (_column, key) in enumerate(pairs))
            found.extend(self.place(table, row) for (row,) in self._conn.execute(
                f"SELECT {self.row_key(table)} FROM live.{_quoted(table)} WHERE NOT {self.dropped(table)} "
                f"AND ({mine}) IN (SELECT {theirs} FROM live.{_quoted(parent)} WHERE {self.dropped(parent)})"
            ).fetchall())
        return found

    def naming(self, table: str, names: Names, redacted: Mapping[int, tuple[str, str | None]]) -> Iterator[Place]:
        """The rows that stay and that name the item. A row of the log counts as it will be written."""
        columns = [name for name, _type, _pk in self.columns(table) if not self.store or (table, name) not in PAGE_TEXT]
        listed = ", ".join(map(_quoted, columns))
        for row, *values in self._conn.execute(
            f"SELECT {self.row_key(table)}, {listed} FROM live.{_quoted(table)} WHERE NOT {self.dropped(table)}"
        ):
            if self.store and table == "store_audit" and json.loads(row)[0] in redacted:
                continue
            if any(names.found_in(value) for value in values):
                yield self.place(table, row)


def _open_beside(path: Path, source: Path) -> sqlite3.Connection:
    """A connection to `path`, which may be `:memory:`, with the old database attached as `live`."""
    conn = sqlite3.connect(path, isolation_level=None, uri=True)
    try:
        with closing(sqlite3.connect(at_rest(source), uri=True)) as old:
            # Each of these is fixed once the first table exists, and an attached file must have the same encoding.
            for pragma in ("encoding", "page_size", "auto_vacuum"):  # nosemgrep: ep-word-set -- SQLite's own names.
                conn.execute(f"PRAGMA main.{pragma} = {_text(str(old.execute(f'PRAGMA {pragma}').fetchone()[0]))}")
        conn.execute("ATTACH DATABASE ? AS live", (at_rest(source),))
        # A temporary table names what goes, so neither it nor a sort ever reaches a disk.
        conn.execute("PRAGMA temp_store = MEMORY")
        # No value of the item is written, so nothing of it is ever deleted here. This is a second protection.
        conn.execute("PRAGMA main.secure_delete = ON")
        return conn
    except BaseException:
        conn.close()
        raise


def rows_that_stay(root: Path, place: Place, removal: Removal) -> Iterator[tuple[Place, dict[str, object]]]:
    """Every row of the database at `place` below `root` that a carry copies as it is, with its values by column. A row
    of the change log that gets a token keeps no word, so it is left out."""
    store, redacted = place == Place(Tree.STATE, STORE_FILENAME), frozenset()
    if store:
        with closing(sqlite3.connect(at_rest(root / place.path), uri=True)) as live:
            redacted = frozenset(f"[{seq}]" for seq in _redactions(live, removal, b"examine"))
    with closing(_open_beside(Path(":memory:"), root / place.path)) as conn:
        source = _Source(conn, place, removal, store=store)
        for table in source.copied():
            columns = [name for name, _type, _pk in source.columns(table)]
            for row, *values in conn.execute(
                f"SELECT {source.row_key(table)}, {', '.join(map(_quoted, columns))} FROM live.{_quoted(table)} "
                f"WHERE NOT {source.dropped(table)}"
            ):
                if table == "store_audit" and row in redacted:
                    continue
                yield source.place(table, row), dict(zip(columns, values, strict=True))


def rows_to_write(
    root: Path, place: Place, removal: Removal, key: bytes,
) -> Iterator[tuple[Place, dict[str, object]]]:
    """Every row of that database as a carry with this `key` must write it, worked out without the SQL of the copy, so
    that a proof can compare the two. The time of a page with new bytes is not known here, and its value is None."""
    from .vault_store.write import frontmatter_json

    bodies = {each.path: body for each, body in removal.changed.items() if each.tree is Tree.VAULT}
    store = place == Place(Tree.STATE, STORE_FILENAME)
    for row, values in rows_that_stay(root, place, removal):
        values = {**values, **removal.rows.get(row, {})}
        body = bodies.get(str(values.get("path"))) if store and row.table in ("store_pages", "store_manifest") else None
        if body is not None:
            digest = hashlib.sha256(body).hexdigest()
            new = {"body": body, "sha256": digest, "canonical_sha256": None, "size": len(body),
                   "frontmatter_json": frontmatter_json(body), "mtime_ns": None}
            values |= {name: value for name, value in new.items() if name in values}
        elif store and row.table == "identities" and str(values["path"]) in bodies:
            values["source_hash"] = hashlib.sha256(bodies[str(values["path"])]).hexdigest()
        yield row, values
    for row, added in removal.added.items():
        if (row.tree, row.path) == (place.tree, place.path):
            yield row, dict(added)
    if store:
        with closing(sqlite3.connect(at_rest(root / place.path), uri=True)) as live:
            for seq, (path, earlier) in _redactions(live, removal, key).items():
                found = live.execute("SELECT * FROM store_audit WHERE seq = ?", (seq,))
                values = dict(zip([column[0] for column in found.description], found.fetchone(), strict=True))
                yield Place(place.tree, place.path, "store_audit", json.dumps([seq])), {
                    **values, "path": path, "from_path": earlier, "sha256": None, "reason": redacted_log.REASON}


# ------------------------------------------------------------------------------------------------------------- examine


@dataclass(frozen=True, slots=True)
class _File:
    place: Place
    path: Path
    database: bool
    store: bool


@dataclass(slots=True)
class _Survey:
    """`examine` with what `carry` needs besides."""

    examined: Examined
    files: list[_File] = field(default_factory=list)
    #: The folders that were empty already, so that an empty folder of the owner stays.
    empty: list[tuple[Tree, str]] = field(default_factory=list)
    links: list[tuple[Place, str]] = field(default_factory=list)
    redacted: dict[int, tuple[str, str | None]] = field(default_factory=dict)
    classes: list[sensitivity_lineage.CarriedClasses] = field(default_factory=list)


def walk(root: Path, without: Path | None) -> Iterator[tuple[str, os.DirEntry[str]]]:
    """Every entry below `root` with its name, in a fixed order. An unreadable folder raises."""
    pending = [("", root)]
    while pending:
        above, folder = pending.pop()
        with os.scandir(folder) as entries:
            found = sorted(entries, key=lambda entry: entry.name)
        for entry in found:
            name = f"{above}/{entry.name}" if above else entry.name
            folder_here = entry.is_dir(follow_symlinks=False)
            if folder_here and without is not None and Path(entry.path).resolve() == without:
                continue
            yield name, entry
            if folder_here:
                pending.append((name, Path(entry.path)))


def _survey_tree(survey: _Survey, tree: Tree, root: Path, removal: Removal, without: Path | None) -> None:
    examined = survey.examined
    going = {place for place in removal.going if not place.table}
    for name, entry in walk(root, without):
        place, path = Place(tree, name), Path(entry.path)
        if entry.is_dir(follow_symlinks=False):
            if not any(path.iterdir()):
                survey.empty.append((tree, name))
            continue
        fate = state_families.fate(tree, name)
        if place in going or (tree is Tree.VAULT and name in removal.pages):
            examined.gone.append(place)
        elif fate is Fate.STOPS:
            examined.block(Code.OLDER_STORE, place)
        elif fate is Fate.LEFT:
            examined.left.append(place)
        elif entry.is_symlink():
            target = os.readlink(path)
            inside = not os.path.isabs(target) and (path.parent / target).resolve().is_relative_to(root.resolve())
            # `move-state` can leave a link from the old name of the state home to the new one, and only to a folder.
            if tree is Tree.HOST and inside and path.is_dir():
                survey.links.append((place, target))
                examined.carried.append(place)
            else:
                examined.block(Code.LINK, place)
        elif not entry.is_file(follow_symlinks=False):
            examined.block(Code.LINK, place)
        elif fate is None:
            examined.block(Code.UNKNOWN_FILE, place)
        elif (owner := state_families.database_name(name)) != name and state_families.is_database(tree, owner):
            # A log that holds something is not in the database yet. An empty one and the shared memory hold nothing.
            if not name.endswith("-shm") and entry.stat(follow_symlinks=False).st_size:
                examined.block(Code.LOG_WAITS, place)
        else:
            database = state_families.is_database(tree, name)
            if database and not is_database(path):
                # An empty file is a database that nothing was written to yet.
                if entry.stat(follow_symlinks=False).st_size:
                    examined.block(Code.UNREADABLE, place)
                    continue
                database = False
            survey.files.append(_File(place, path, database, database and place == Place(Tree.STATE, STORE_FILENAME)))
            examined.carried.append(place)


def _exclusive_digests(source: Folders, survey: _Survey, removal: Removal) -> set[str]:
    """The digests of the removed files whose bytes no file that stays shares."""
    removed: dict[int, set[str]] = {}
    for name in removal.pages:
        path = source.vault / name
        if path.is_file():
            removed.setdefault(path.stat().st_size, set()).add(sha256_of(path))
    removed.pop(0, None)
    for file in survey.files:
        if file.place.tree is Tree.VAULT and (digests := removed.get(file.path.stat().st_size)):
            digests.discard(sha256_of(file.path))
    return {digest for digests in removed.values() for digest in digests}


def sha256_of(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def searched(place: Place) -> bool:
    """Whether a carried file's text is searched here. The plan searches the text of the owner's own files."""
    if place.tree is not Tree.VAULT:
        return True
    return (reserved_paths.classify_logical(place.path).descriptor_id is not None
            or place.path.endswith(trash_metadata.METADATA_SUFFIX))


def _names_of(source: Folders, survey: _Survey, removal: Removal) -> Names:
    texts = {*removal.names, *removal.identities, *_exclusive_digests(source, survey, removal)}
    if any(file.store for file in survey.files):
        # Another page can live today at a path that the item once had, so that path would name the other page.
        texts |= earlier_paths(source, removal.pages, removal.names) - {
            file.place.path for file in survey.files if file.place.tree is Tree.VAULT}
    paths = {name for name in texts if "/" in name}
    return Names(removal.pages | paths, texts - paths, removal.phrases)


def earlier_paths(source: Folders, pages: Collection[str], names: Iterable[str] = ()) -> set[str]:
    """The other paths by which the change log knows the item, without those where the store has a page today. The
    log's rows of each of them get a token (`_redactions`)."""
    store = source.state / STORE_FILENAME
    if not store.is_file() or not is_database(store):
        return set()
    with closing(sqlite3.connect(at_rest(store), uri=True)) as conn:
        staying = _stored_paths(conn) - set(pages)
        return redacted_log.earlier_names(conn, {*pages, *names}, staying) - staying


def _redactions(conn: sqlite3.Connection, removal: Removal, key: bytes) -> dict[int, tuple[str, str | None]]:
    """The rows of the change log that get a token."""
    return redacted_log.redactions(conn, {*removal.pages, *removal.names}, _stored_paths(conn) - removal.pages, key)


def check_store(state: Path) -> None:
    """Refuse a store that is damaged or has another schema, before anything asks it for a page. Even the layout of the
    vault is read through the store. Raises `CarryRefused`."""
    path = state / STORE_FILENAME
    try:
        if not path.is_file() or not path.stat().st_size:
            return
        with closing(sqlite3.connect(at_rest(path), uri=True)) as live:
            tables = {name for (name,) in live.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            version = live.execute(
                "SELECT value FROM store_meta WHERE key = ?", (schema.META_SCHEMA_VERSION,)
            ).fetchone() if "store_meta" in tables else None
            if version is not None and str(version[0]) == str(schema.SCHEMA_VERSION) and set(schema.TABLES) <= tables:
                _stored_paths(live)
                return
            code = Code.STORE_SCHEMA
    except (OSError, sqlite3.Error):
        code = Code.UNREADABLE
    raise CarryRefused({code: [Place(Tree.STATE, STORE_FILENAME)]})


def _stored_paths(conn: sqlite3.Connection) -> set[str]:
    return {path for (path,) in conn.execute("SELECT path FROM store_pages UNION ALL SELECT path FROM store_binaries")}


def _examine_database(
    survey: _Survey, file: _File, vault: Path, removal: Removal, names: Names, key: bytes,
) -> list[Place]:
    """Check one database, and return the rows in it that name the item."""
    examined, naming = survey.examined, []
    with closing(_open_beside(Path(":memory:"), file.path)) as conn:
        source = _Source(conn, file.place, removal, store=file.store)
        if file.store:
            with closing(sqlite3.connect(at_rest(file.path), uri=True)) as live:
                unknown = store_guard.unclassified(live)
                if unknown:
                    examined.block(Code.UNKNOWN_TABLE, *(source.place(table, "") for table in unknown))
                    return []
                if live.execute("SELECT EXISTS(SELECT 1 FROM store_derivation_queue)").fetchone()[0]:
                    examined.block(Code.WORK_WAITS, source.place("store_derivation_queue", ""))
                survey.redacted = _redactions(live, removal, key)
                examined.redacted = len(survey.redacted)
                # A binary's digest is also in its custody rows, so nobody changes one here.
                examined.block(Code.CANNOT_CHANGE, *(
                    place for place in removal.changed if place.tree is Tree.VAULT and live.execute(
                        "SELECT 1 FROM store_binaries WHERE path = ?", (place.path,)).fetchone()
                ))
                if live.execute("SELECT 1 FROM store_mode WHERE id = 1 AND mode = ?", (mode.STORE_MODE,)).fetchone():
                    try:
                        survey.classes = sensitivity_lineage.classes_to_carry(
                            live, vault, sorted(removal.pages),
                            {place.path: body for place, body in removal.changed.items() if place.tree is Tree.VAULT},
                        )
                    except sensitivity_lineage.CarryUnsettled:
                        examined.block(Code.WORK_WAITS, source.place("sensitivity_items", ""))
                    examined.kept_names = sum(len(each.names) for each in survey.classes)
            fixed = frozenset(schema.APPEND_ONLY_TABLES) - _LOSABLE_LOGS
            examined.block(Code.HISTORY_ROW, *(each for each in source.listed if each.table in fixed))
        for table in sorted(source.virtual):
            if not source.derived(table):
                examined.block(Code.UNKNOWN_TABLE, source.place(table, ""))
        gone: list[Place] = []
        for table in source.copied():
            gone.extend(source.gone(table))
            examined.block(Code.TIED_ROW, *source.tied(table))
            naming.extend(source.naming(table, names, survey.redacted if file.store else {}))
        examined.gone.extend(gone)
        examined.block(Code.NOT_FOUND, *(source.listed - set(gone)), *source.absent())
    return naming


def _check_changes(
    source: Folders, survey: _Survey, removal: Removal, names: Names, owners_files: bool,
) -> list[Place]:
    """Check the files that get new bytes, and return those whose new bytes still name the item."""
    from .vault_store import relationship_files

    examined, naming = survey.examined, []
    files = {file.place: file for file in survey.files}
    for place, body in removal.changed.items():
        file = files.get(place)
        if file is None:
            examined.block(Code.NOT_FOUND, place)
            continue
        page = place.tree is Tree.VAULT and place.path.endswith(".md")
        try:
            related = page and (
                (source.vault / (place.path + reserved_paths.RELATIONS_FILE_SUFFIX)).exists()
                or any(relationship_files.authored_page(place.path, text)[1] for text in (file.path.read_bytes(), body))
            )
        except OpError:
            related = True
        if related or is_database(file.path):
            examined.block(Code.CANNOT_CHANGE, place)
        if (owners_files or searched(place)) and names.found_in(body):
            naming.append(place)
    return naming


def _require_folders(source: Folders) -> None:
    missing = [Place(tree, "") for tree, path in source.trees() if not path.is_dir()]
    if missing:
        raise CarryRefused({Code.FOLDER_MISSING: missing})
    check_store(source.state)


def _survey(source: Folders, removal: Removal, key: bytes, owners_files: bool = False) -> _Survey:
    survey = _Survey(Examined())
    examined = survey.examined
    for tree, root in source.trees():
        try:
            _survey_tree(survey, tree, root, removal, source.state.resolve() if tree is Tree.HOST else None)
        except OSError as error:
            raise CarryRefused({Code.UNREADABLE: [Place(tree, _inside(root, error.filename))]}) from error
    names = examined.names = _names_of(source, survey, removal)
    naming = _check_changes(source, survey, removal, names, owners_files)
    for file in survey.files:
        try:
            if file.database:
                naming.extend(_examine_database(survey, file, source.vault, removal, names, key))
            elif (file.place not in removal.changed and (owners_files or searched(file.place))
                  and _file_names(examined, file, names)):
                naming.append(file.place)
        except (OSError, sqlite3.Error):
            examined.block(Code.UNREADABLE, file.place)
    # A name of a file, a folder or a link can hold the item's name too.
    spelled = [(file.place, file.place.path) for file in survey.files]
    spelled += [(Place(tree, name), name) for tree, name in survey.empty]
    spelled += [(place, f"{place.path}\n{link}") for place, link in survey.links]
    known = set(naming)
    naming.extend(place for place, text in spelled if place not in known and names.found_in(text))
    _check_listed(source, survey, removal)
    examined.named = [place for place in naming if place in removal.stays]
    examined.block(Code.NAMES_ITEM, *(place for place in naming if place not in removal.stays))
    examined.blockers = {code: places for code, places in examined.blockers.items() if places}
    return survey


def _file_names(examined: Examined, file: _File, names: Names) -> bool:
    """Whether a file that is copied byte for byte names the item.

    A long value of a SQLite file has gaps in the file's own bytes, so its rows are read too. A person can have sent a
    damaged or a half file, or one that needs a module which is not here. That is no reason to stop the run, so such a
    file is named in `Examined.unsearched`.
    """
    if names.found_in_file(file.path):
        return True
    if not is_database(file.path):
        return False
    try:
        with closing(sqlite3.connect(at_rest(file.path), uri=True)) as conn:
            conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
            tables = [name for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND sql IS NOT NULL")]
            return any(
                names.found_in(value) for table in tables for row in conn.execute(f"SELECT * FROM {_quoted(table)}")
                for value in row
            )
    except sqlite3.Error:
        examined.unsearched.append(file.place)
        return False


def _check_listed(source: Folders, survey: _Survey, removal: Removal) -> None:
    """Refuse a listed page, file or database that does not exist: the list was made for other state."""
    gone = {place for place in survey.examined.gone if not place.table}
    missing = {place for place in removal.going if not place.table} - gone
    pages = removal.pages - {place.path for place in gone if place.tree is Tree.VAULT}
    store = next((file.path for file in survey.files if file.store), None)
    if pages and store is not None:
        with closing(sqlite3.connect(at_rest(store), uri=True)) as conn:
            pages -= _stored_paths(conn)
    databases = {file.place for file in survey.files if file.database}
    missing |= {place for place in {*removal.going, *removal.added} if place.table and Place(place.tree, place.path) not in databases}
    survey.examined.block(Code.NOT_FOUND, *missing, *(Place(Tree.VAULT, page) for page in pages))


def _inside(root: Path, filename: object) -> str:
    try:
        return Path(str(filename)).relative_to(root).as_posix()
    except ValueError:
        return ""


@contextmanager
def layout_of(vault: Path) -> Iterator[None]:
    """Name paths by the layout of the old vault. The run is a process of its own, so nothing else reads the binding."""
    before = kbdir.bound()
    kbdir.bind(layout.managed_of(vault))
    try:
        yield
    finally:
        kbdir.bind(before)


def examine(source: Folders, removal: Removal, *, owners_files: bool = False) -> Examined:
    """What a carry would do, and every reason not to run it. It reads the old state and writes nothing. Raises
    `CarryRefused` when a folder or the store itself cannot be read. `owners_files` searches the text of the owner's
    own pages and files too."""
    _require_folders(source)
    with layout_of(source.vault):
        # The tokens are not shown, so this key never meets a carry.
        return _survey(source, removal, b"examine", owners_files).examined


# ----------------------------------------------------------------------------------------------------------- the copy


def carry(source: Folders, target: Folders, removal: Removal, key: bytes) -> Examined:
    """Copy the account's state to `target` without the item, or refuse before anything is written. Return what it did.

    `key` makes the tokens of the change log. Only the run holds it, and it ends with the run. After a refusal with
    `COPY_DIFFERS`, or any other error, `target` must be discarded.
    """
    if len(key) < 32:
        raise ValueError("the token key needs 32 random bytes")
    if {tree for tree, _ in source.trees()} != {tree for tree, _ in target.trees()}:
        raise ValueError("source and target must name the same folders")
    _require_folders(source)
    filled = [Place(tree, "") for tree, path in target.trees() if path.exists() and any(
        not target.state.is_relative_to(entry) for entry in path.iterdir()
    )]
    if filled:
        raise CarryRefused({Code.TARGET_NOT_EMPTY: filled})
    with layout_of(source.vault):
        survey = _survey(source, removal, key)
        if survey.examined.blockers:
            raise CarryRefused(survey.examined.blockers)
        _copy(source, target, removal, survey, key)
    return survey.examined


def _copy(source: Folders, target: Folders, removal: Removal, survey: _Survey, key: bytes) -> None:
    roots, targets = dict(source.trees()), dict(target.trees())
    if source.host is not None and target.host is not None and source.state.is_relative_to(source.host):
        # The state folder lies inside the home, and the folders above it keep their modes too.
        _make_folder(source.host, target.host, source.state.parent.relative_to(source.host).as_posix())
    for tree, root in roots.items():
        _make_folder(root, targets[tree], "")
    for tree, name in survey.empty:
        if state_families.fate(tree, name) in (Fate.CARRIED, None):
            _make_folder(roots[tree], targets[tree], name)
    # The store comes last, because it records the times of the changed pages as they are on the new disk.
    for file in sorted(survey.files, key=lambda each: each.store):
        new = targets[file.place.tree] / file.place.path
        _make_folder(roots[file.place.tree], targets[file.place.tree], Path(file.place.path).parent.as_posix())
        if file.store:
            _carry_store(target, file, new, removal, survey, key)
        elif file.database:
            _carry_database(file, new, removal)
        elif (body := removal.changed.get(file.place)) is not None:
            _write(file.path, new, body)
        else:
            shutil.copy2(file.path, new, follow_symlinks=False)
            if new.stat().st_size != file.path.stat().st_size:
                raise CarryRefused({Code.COPY_DIFFERS: [file.place]})
    for place, link in survey.links:
        _make_folder(roots[place.tree], targets[place.tree], Path(place.path).parent.as_posix())
        os.symlink(link, targets[place.tree] / place.path)
    _keep_folder_times(roots, targets)
    for root in targets.values():
        if not any(root != other and root.is_relative_to(other) for other in targets.values()):
            cloud_import.flush_to_disk(root)


def _make_folder(root: Path, target: Path, name: str) -> None:
    """Make a folder with the mode of the old one, and the folders above it."""
    parts = Path(name).parts
    target.mkdir(parents=True, exist_ok=True)
    os.chmod(target, stat.S_IMODE(root.stat().st_mode))
    for end in range(1, len(parts) + 1):
        new = target.joinpath(*parts[:end])
        if not new.exists():
            new.mkdir()
            os.chmod(new, stat.S_IMODE(root.joinpath(*parts[:end]).stat().st_mode))


def _keep_folder_times(roots: Mapping[Tree, Path], targets: Mapping[Tree, Path]) -> None:
    """Give each new folder the times of the old one, the deepest first, as the copy of a file keeps its times."""
    for tree, target in targets.items():
        for folder, _folders, _files in os.walk(target, topdown=False):
            old = roots[tree] / Path(folder).relative_to(target)
            if old.is_dir():
                times = old.stat()
                os.utime(folder, ns=(times.st_atime_ns, times.st_mtime_ns))


def _write(old: Path, new: Path, body: bytes) -> None:
    with new.open("xb") as stream:
        stream.write(body)
    os.chmod(new, stat.S_IMODE(old.stat().st_mode))


def _fill(
    conn: sqlite3.Connection, source: _Source, tables: Iterable[str],
    values: Mapping[str, Mapping[str, str]] = MappingProxyType({}),
) -> set[str]:
    """Make `tables`, copy the rows that stay, with `values` in place of the old ones, then make indexes, views and
    triggers, so that no trigger fires on the copy. Return the names of the objects that the old file's store mode owns."""
    made = set(tables)
    for name, sql in source.tables.items():
        if name in made:
            conn.execute(sql)
    copied = [name for name in source.copied() if name in made]
    for table in copied:
        table_copy.copy_rows(conn, table, values=values.get(table, {}), where=f"NOT {source.dropped(table)}")
    table_copy.copy_counters(conn, copied)
    owned = {name for (name,) in conn.execute("SELECT name FROM live.store_mode_objects")} if source.store else set()
    for kind in ("index", "view", "trigger"):  # nosemgrep: ep-word-set -- SQLite's schema kinds, in build order.
        for name, owner, sql in conn.execute(
            "SELECT name, tbl_name, sql FROM live.sqlite_master WHERE type = ? AND sql IS NOT NULL ORDER BY rowid", (kind,)
        ).fetchall():
            if kind == "view" or owner in made:
                # The owners make their own triggers again, with the tables that those write.
                if kind != "trigger" or name not in owned:
                    conn.execute(sql)
    for pragma in ("user_version", "application_id"):  # nosemgrep: ep-word-set -- SQLite's own names.
        value = int(conn.execute(f"PRAGMA live.{pragma}").fetchone()[0])
        conn.execute(f"PRAGMA main.{pragma} = {value}")
    return owned


def _finish_database(conn: sqlite3.Connection, file: _File) -> None:
    """Check the copy alone, and give it the journal mode of the old file."""
    broken_before = len(conn.execute("PRAGMA live.foreign_key_check").fetchall())
    conn.execute("DETACH DATABASE live")
    if (conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or len(conn.execute("PRAGMA foreign_key_check").fetchall()) > broken_before):
        raise CarryRefused({Code.COPY_DIFFERS: [file.place]})
    with file.path.open("rb") as stream:
        header = stream.read(20)
    # Byte 18 of the file is 2 for a database in WAL mode (SQLite's file format).
    if header[18] == 2:
        conn.execute("PRAGMA journal_mode = WAL")


def _carry_database(file: _File, new: Path, removal: Removal) -> None:
    with closing(_open_beside(_fresh(file, new), file.path)) as conn:
        source = _Source(conn, file.place, removal, store=False)
        conn.execute("BEGIN")
        _fill(conn, source, source.tables, source.new_values())
        for place, values in source.added.items():
            conn.execute(
                f"INSERT INTO main.{_quoted(place.table)}({', '.join(map(_quoted, values))}) "
                f"VALUES ({', '.join('?' * len(values))})", tuple(values.values()))
        conn.execute("COMMIT")
        _finish_database(conn, file)
    _keep_file_facts(file, new)


def _fresh(file: _File, new: Path) -> Path:
    """An empty file with the old one's mode, so that a private database is never open to others."""
    with new.open("xb"):
        pass
    os.chmod(new, stat.S_IMODE(file.path.stat().st_mode))
    return new


def _keep_file_facts(file: _File, new: Path) -> None:
    times = file.path.stat()
    os.utime(new, ns=(times.st_atime_ns, times.st_mtime_ns))


def _carry_store(
    target: Folders, file: _File, new: Path, removal: Removal, survey: _Survey, key: bytes,
) -> None:
    """Copy the canonical store, redact the item's rows of the log, and leave every derived table empty."""
    from .collection_store.native_operands import FileRole, register_native_operands

    with closing(_open_beside(_fresh(file, new), file.path)) as conn:
        # An expression index of typed fields reads its metadata from the copy's own tables.
        register_native_operands(conn, databases={FileRole.STORE: "main"})
        source = _Source(conn, file.place, removal, store=True)
        # The store's own schema keeps its derived tables, empty. The owners of store mode make theirs again below.
        copied = set(source.copied())
        tables = [name for name in source.tables if name in schema.TABLES or name in copied]
        values = {**source.new_values(), **_new_values(conn, target.vault, removal, survey.redacted)}
        conn.execute("BEGIN")
        owned = _fill(conn, source, tables, values)
        row = conn.execute("SELECT revision FROM main.store_mode WHERE id = 1 AND mode = ?", (mode.STORE_MODE,)).fetchone()
        if row is not None:
            _restart_owners(conn, int(row[0]), owned, survey.classes, lambda path: redacted_log.token(key, path, 0))
        conn.execute("COMMIT")
        _finish_database(conn, file)
    _keep_file_facts(file, new)


def _new_values(
    conn: sqlite3.Connection, vault: Path, removal: Removal, redacted: Mapping[int, tuple[str, str | None]],
) -> dict[str, dict[str, str]]:
    """The SQL of each store column that gets another value: the tokens in the log, and the pages with new bytes.

    The values stand in temporary tables, which are in memory. So the copy takes them in its one insert, and the old
    value never reaches the new disk, not even in a page that a later write uses again.
    """
    from .vault_store.write import frontmatter_json

    conn.execute("CREATE TEMP TABLE new_log(key INTEGER PRIMARY KEY, path TEXT, from_path TEXT, sha256 TEXT, reason TEXT)")
    conn.executemany("INSERT INTO temp.new_log VALUES (?, ?, ?, NULL, ?)", [
        (seq, path, earlier, redacted_log.REASON) for seq, (path, earlier) in redacted.items()])
    conn.execute("CREATE TEMP TABLE new_page(key TEXT PRIMARY KEY, body, sha256, canonical_sha256, size, frontmatter_json, "
                 "mtime_ns) WITHOUT ROWID")
    conn.executemany("INSERT INTO temp.new_page VALUES (?, ?, ?, NULL, ?, ?, ?)", [
        (place.path, body, hashlib.sha256(body).hexdigest(), len(body), frontmatter_json(body),
         (vault / place.path).stat().st_mtime_ns)
        for place, body in removal.changed.items() if place.tree is Tree.VAULT])

    def taken(table: str, key: str, new: str, *columns: str, **named: str) -> dict[str, str]:
        row = f"live.{_quoted(table)}"
        return {column: f"CASE WHEN {row}.{key} IN (SELECT key FROM temp.{new}) THEN (SELECT each.{value} FROM temp.{new} "
                        f"AS each WHERE each.key = {row}.{key}) ELSE {row}.{column} END"
                for column, value in (*zip(columns, columns, strict=True), *named.items())}

    return {
        "store_audit": taken("store_audit", "seq", "new_log", "path", "from_path", "sha256", "reason"),
        "store_pages": taken("store_pages", "path", "new_page", "body", "sha256", "size", "frontmatter_json", "mtime_ns"),
        "store_manifest": taken("store_manifest", "path", "new_page", "sha256", "canonical_sha256", "size", "mtime_ns"),
        "identities": taken("identities", "path", "new_page", source_hash="sha256"),
    }


def _restart_owners(
    conn: sqlite3.Connection, revision: int, owned: set[str],
    classes: list[sensitivity_lineage.CarriedClasses], stand_in: Callable[[str], str],
) -> None:
    """Make the owners' derived tables again, empty, keep the item's classes, and owe a whole owner pass."""
    from . import vault
    from .vault_store import migrate, rederive

    created = {name: kind for group in migrate.create_owner_schema(conn) for name, kind in group.items()}
    # The pass derives the link rows of files that the store does not own only when it makes these tables itself.
    for table in migrate._tables_created_by(vault.create_inbound_schema):
        conn.execute(f"DROP TABLE main.{_quoted(table)}")
    present = migrate.schema_objects(conn)
    conn.executemany("INSERT OR IGNORE INTO main.store_mode_objects(name, type) VALUES (?, ?)", list(created.items()))
    conn.executemany("DELETE FROM main.store_mode_objects WHERE name = ?",
                     [(name,) for name in owned | created.keys() if name not in present])
    sensitivity_lineage.keep_carried_classes(conn, classes, stand_in)
    sensitivity_lineage.start_again(conn)
    rederive.clear(conn)
    rederive.record_overlay_change(conn, revision)
