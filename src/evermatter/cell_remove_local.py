"""Build the clean copy of a cell's state and prove it (OpenSpec remove-item-from-cloud-cell, task 4).

`apply` runs on a stopped cell. It makes the approved plan again, records what stays, copies the state without the item,
and compares the copy with that record. `verify` runs after the cell has started on the copy and built its indexes, while
its routes are still closed, and looks at everything that the cell made. `restored` compares a restore of the clean backup
with the same record, before the older backups go.

The old state is only read. What the second proof needs lies in one record on the scratch volume of the run. It holds the
words that were searched for, so the volume must be destroyed with the run. Every place in it is a keyed digest. A run
that stops leaves no record behind.

What a proof rests on:

* Each file and each row that stays is counted in the old state and in the copy, by its key and its content. The expected
  rows are worked out in Python, and the copy writes them in SQL.
* Every file of the copy, and every table of every database, is searched. A place that names the item must be one that the
  approved plan lists as staying.
* The raw bytes of a database hold no name that none of its rows holds.
* What the cell builds later can only repeat what stays. So a name or a phrase that no staying place holds is a fault
  wherever it is found.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import stat
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import closing
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from types import MappingProxyType

import numpy as np

from . import cell_remove, cell_remove_carry, face_store, reserved_paths, state_families
from .cell_remove_carry import Folders, Names, Place, Removal, at_rest
from .cell_remove_phrases import Phrases
from .cell_remove_rebuilt import blob
from .cell_remove_request import Request
from .collection_store import replica, schema
from .collection_store.connection import STORE_FILENAME
from .collection_store.table_copy import quoted
from .state_families import Tree
from .vault_store import mode, rederive, sensitivity_lineage

RECORD = "record.json"
_STORE = Place(Tree.STATE, STORE_FILENAME)
_INDEX = Place(Tree.STATE, reserved_paths.FACE_INDEX_PATH)
_PEOPLE = Place(Tree.STATE, reserved_paths.FACE_PEOPLE_PATH)
_SETTINGS = "store_meta"
#: The tables that the carry fills for the owner passes, each with a rule of its own in `_check_restarted`.
# nosemgrep: ep-word-set -- table names that the store schema fixes.
_RESTARTED = frozenset({"store_mode_objects", sensitivity_lineage.RETIRED, sensitivity_lineage.RETIRED_UNKNOWN})
#: The tables that the cell must leave as they are while nobody can save.
# nosemgrep: ep-word-set -- table names that the store schema fixes.
_SETTLED = frozenset({"identities", "store_binaries", "items", "item_rows"})
#: The bookkeeping of the owner passes, which start again on the copy.
_OWNER_KEYS = frozenset({*rederive.KEYS, sensitivity_lineage.READY, sensitivity_lineage.DIGEST,
                         sensitivity_lineage.NAME_PROOF, sensitivity_lineage.PAGES_STAMP})


class Fault(StrEnum):
    """Why a copy is not proven."""

    NOT_EMPTY = "NOT_EMPTY"
    NO_RECORD = "NO_RECORD"
    FILE_MISSING = "FILE_MISSING"
    FILE_ADDED = "FILE_ADDED"
    FILE_CHANGED = "FILE_CHANGED"
    ROWS_DIFFER = "ROWS_DIFFER"
    JOIN_BROKEN = "JOIN_BROKEN"
    FACE_LEFT = "FACE_LEFT"
    GROUP_DIFFERS = "GROUP_DIFFERS"
    NAMES_ITEM = "NAMES_ITEM"
    ITEM_BACK = "ITEM_BACK"
    REPLICA_DIFFERS = "REPLICA_DIFFERS"
    WORK_WAITS = "WORK_WAITS"


#: What to do about each fault.
REMEDY: Mapping[Fault, str] = MappingProxyType({
    Fault.NOT_EMPTY: "Give the run an empty scratch volume.",
    Fault.NO_RECORD: "The scratch volume holds no record of this run. Start the cell on the old volume.",
    Fault.WORK_WAITS: "The cell has not finished its work. Run the proof again when it has.",
    **{fault: "The copy is not clean. Start the cell on the old volume, and destroy the new one." for fault in (
        Fault.FILE_MISSING, Fault.FILE_ADDED, Fault.FILE_CHANGED, Fault.ROWS_DIFFER, Fault.JOIN_BROKEN, Fault.FACE_LEFT,
        Fault.GROUP_DIFFERS, Fault.NAMES_ITEM, Fault.ITEM_BACK, Fault.REPLICA_DIFFERS)},
})


class NotProven(RuntimeError):
    """The copy must not be used. `faults` gives the places of each fault, which no log may show."""

    def __init__(self, faults: Mapping[Fault, Iterable[Place]]) -> None:
        self.faults = {fault: tuple(sorted(set(places))) for fault, places in faults.items()}
        super().__init__("; ".join(
            f"{fault.value} ({len(places)}): {REMEDY[fault]}" for fault, places in self.faults.items()))


@dataclass(slots=True)
class Record:
    """What stays, as the run saw it in the old state. Each key that stands for a place is a digest with `key`."""

    key: str
    #: Each file and link that stays, with the digest of its kind, its mode and its content.
    files: dict[str, str] = field(default_factory=dict)
    #: The files among them that only the owner changes.
    owners: list[str] = field(default_factory=list)
    #: The pages that the run changes, whose files get a new time.
    changed: list[str] = field(default_factory=list)
    #: The count and the sum of the rows of each table that stays.
    tables: dict[str, list[str]] = field(default_factory=dict)
    #: The files and tables that no backup holds.
    unsaved: list[str] = field(default_factory=list)
    #: Whether the old store had published a replica, so that the cell must publish one again.
    published: bool = False
    #: The last row of each log that only grows, as the copy has it.
    logs: dict[str, int] = field(default_factory=dict)
    #: The files of the item.
    gone: list[str] = field(default_factory=list)
    #: The names and phrases that places which stay hold.
    kept: list[str] = field(default_factory=list)
    #: What was searched for.
    paths: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    phrases: list[list[str]] = field(default_factory=list)

    def of(self, *parts: object) -> str:
        return _digest(self.key, parts)

    def place(self, place: Place) -> str:
        return self.of(place.tree, place.path, place.table, place.row)

    def names(self) -> Names:
        return Names(self.paths, self.texts, Phrases.of_runs(self.phrases) if self.phrases else None)


@dataclass(frozen=True, slots=True)
class Proof:
    """What a proven copy holds, in counts."""

    files: int
    rows: int
    named: int


Step = Callable[[str], None]


def _no_step(_name: str) -> None:
    return None


def _digest(key: str, parts: object) -> str:
    return hashlib.blake2b(repr(parts).encode("utf-8", "surrogatepass"), key=bytes.fromhex(key), digest_size=32).hexdigest()


# --------------------------------------------------------------------------------------------------------- the two runs


def apply(source: Folders, target: Folders, scratch: Path, request: Request, *, step: Step = _no_step) -> Proof:
    """Write the state of `source` to `target` without the item of this approved request, and prove it. `scratch` keeps
    the record for the later proofs. After any error the target must be destroyed, and the cell can start on `source` as before.
    `step` hears the name of each step before it starts."""
    _require_empty(scratch)
    try:
        step("plan")
        removal = cell_remove.approved(source, request).settled.removal
        step("record")
        key = secrets.token_bytes(32)
        record = recorded(source, removal, key)
        _keep(scratch, record)
        step("carry")
        cell_remove_carry.carry(source, target, removal, key)
        step("prove")
        proof = prove(source, target, removal, record)
        step("keep")
        _keep(scratch, record)
        return proof
    except BaseException:
        clear(scratch)
        raise


def verify(serving: Folders, scratch: Path, *, step: Step = _no_step) -> Proof:
    """Prove the state again that the cell made on the copy. The cell runs, and its routes are closed. The record stays
    for the check of the restored backup."""
    record = _read(scratch)
    resting = scratch / "serving"
    _remove(resting)
    try:
        step("copy")
        resting.mkdir()
        state = cell_remove.resting_copy(serving, resting, whole=True)
        step("prove")
        return _prove_built(state, record)
    finally:
        _remove(resting)


def restored(copy: Folders, scratch: Path) -> Proof:
    """Compare a restore of the clean backup with the record, and search it. It must hold what `apply` proved, apart from
    the files that no backup holds."""
    record, faults, named = _read(scratch), _Faults(), 0
    kept = set(record.kept)
    with cell_remove_carry.layout_of(copy.vault):
        files, rows = _compare(copy, record, faults, without=frozenset(record.unsaved))
        _check_joins(copy, faults)
        for place, forms in _naming(copy, record.names(), faults):
            named += 1
            if {record.of("form", form) for form in forms} - kept:
                faults.add(Fault.NAMES_ITEM, place)
    faults.check()
    return Proof(files, rows, named)


def clear(scratch: Path) -> None:
    """Remove everything that the run wrote to its scratch volume."""
    for entry in scratch.iterdir():
        if entry.name != "lost+found":  # the file system's own folder, which only root can read
            _remove(entry)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _require_empty(scratch: Path) -> None:
    if any(entry.name != "lost+found" for entry in scratch.iterdir()):
        raise NotProven({Fault.NOT_EMPTY: ()})


def _read(scratch: Path) -> Record:
    try:
        return Record(**json.loads((scratch / RECORD).read_text(encoding="ascii")))
    except FileNotFoundError:
        raise NotProven({Fault.NO_RECORD: ()}) from None


def _keep(scratch: Path, record: Record) -> None:
    file = scratch / RECORD
    with open(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="ascii") as stream:
        json.dump(asdict(record), stream)
        stream.flush()
        os.fsync(stream.fileno())


# ------------------------------------------------------------------------------------------------------- what must stay


def recorded(source: Folders, removal: Removal, key: bytes) -> Record:
    """Everything that a carry with this `key` must write, read from the old state."""
    with cell_remove_carry.layout_of(source.vault):
        examined = cell_remove_carry.examine(source, removal, owners_files=True)
        if examined.blockers:
            raise cell_remove_carry.CarryRefused(examined.blockers)
        names = examined.names
        assert names is not None
        record = Record(
            key=secrets.token_bytes(32).hex(), paths=list(names.paths), texts=list(names.texts),
            phrases=[list(run) for run in names.phrases.runs()] if names.phrases is not None else [])
        record.gone = [record.place(Place(Tree.VAULT, path)) for path in sorted(removal.pages)]
        record.changed = [record.place(place) for place in sorted(removal.changed) if place.tree is Tree.VAULT]
        roots = dict(source.trees())
        for place in examined.carried:
            path = roots[place.tree] / place.path
            record.files[record.place(place)] = _file(record, place, path, removal.changed.get(place))
            if place.tree is Tree.VAULT and not cell_remove_carry.searched(place):
                record.owners.append(record.place(place))
            if _has_rows(place, path):
                sums = _sums(record, cell_remove_carry.rows_to_write(roots[place.tree], place, removal, key))
                record.tables.update(sums)
                record.unsaved += sums if _unsaved(place) else []
            if _unsaved(place):
                record.unsaved.append(record.place(place))
        record.published = _published(source) is not None
    return record


def _unsaved(place: Place) -> bool:
    """Whether a backup of the cell leaves this file out, so that a restore does not have it."""
    from .cell_backup import STATE_EXCLUDES

    below = PurePosixPath(place.path)
    return place.tree is Tree.INIT or place.tree is Tree.STATE and any(
        fnmatchcase(part.as_posix(), name) for part in (below, *below.parents) for name in STATE_EXCLUDES)


def _published(folders: Folders) -> str | None:
    """The digest of the replica that the store says it published."""
    path = folders.state / _STORE.path
    if not path.is_file() or not path.stat().st_size:
        return None
    with closing(sqlite3.connect(at_rest(path), uri=True)) as conn:
        found = conn.execute(
            "SELECT value FROM store_meta WHERE key = ?", (schema.META_LAST_PUBLISHED_REPLICA_SHA256,)).fetchone()
    return None if found is None or found[0] is None else str(found[0])


def _has_rows(place: Place, path: Path) -> bool:
    return (state_families.is_database(place.tree, place.path) and not path.is_symlink()
            and cell_remove_carry.is_database(path))


def _file(record: Record, place: Place, path: Path, body: bytes | None = None) -> str:
    """One word for a file's kind, mode and content. The content of the service's databases is counted by rows."""
    found = path.lstat()
    if stat.S_ISLNK(found.st_mode):
        return record.of("link", os.readlink(path))
    bits = stat.S_IMODE(found.st_mode)
    if _has_rows(place, path):
        return record.of("database", bits)
    return record.of("file", bits, cell_remove_carry.sha256_of(path) if body is None else hashlib.sha256(body).hexdigest())


def _sums(record: Record, rows: Iterable[tuple[Place, Mapping[str, object]]]) -> dict[str, list[str]]:
    """The count of each table's rows, and the sum of their digests, which does not depend on their order."""
    new = set(record.changed)
    found: dict[tuple[Tree, str, str], list[int]] = {}
    for place, values in rows:
        if place.path == _STORE.path and (
                place.table in _RESTARTED or place.table == _SETTINGS and _of_an_owner(str(values["key"]))):
            continue
        if (new and place.path == _STORE.path and "mtime_ns" in values
                and record.place(Place(Tree.VAULT, str(values.get("path")))) in new):
            values = {**values, "mtime_ns": None}  # the time of a page with new bytes is the time of its new file
        _add(found.setdefault((place.tree, place.path, place.table), [0, 0]), record, place, values)
    return {record.of(*table): [str(count), f"{total:x}"] for table, (count, total) in found.items()}


def _of_an_owner(key: str) -> bool:
    return key in _OWNER_KEYS or key.startswith(sensitivity_lineage.ROWS_STAMP)


def _add(held: list[int], record: Record, place: Place, values: Mapping[str, object]) -> None:
    # The cell writes the identity of a page again when it derives the page, so that row has its path as its only key.
    row = "" if place.table == "identities" else place.row
    held[0] += 1
    held[1] = (held[1] + int(record.of(row, sorted(values.items())), 16)) % (1 << 256)


# ------------------------------------------------------------------------------------------------------- the first proof


class _Faults:
    def __init__(self) -> None:
        self.found: dict[Fault, list[Place]] = {}

    def add(self, fault: Fault, *places: Place) -> None:
        if places:
            self.found.setdefault(fault, []).extend(places)

    def check(self) -> None:
        if self.found:
            raise NotProven(self.found)


def prove(source: Folders, target: Folders, removal: Removal, record: Record) -> Proof:
    """Compare the copy with the record of the old state, and search all of it. Fills in what `verify` needs."""
    faults = _Faults()
    with cell_remove_carry.layout_of(target.vault):
        files, rows = _compare(target, record, faults)
        _check_restarted(source, target, faults)
        _check_joins(target, faults)
        _check_faces(source, target, removal, faults)
        store = target.state / _STORE.path
        record.logs = _log_ends(store) if store.is_file() and store.stat().st_size else {}
        named, kept = 0, set()
        started: list[tuple[Place, frozenset[str]]] = []
        for place, forms in _naming(target, record.names(), faults):
            if place.path == _STORE.path and place.table in _RESTARTED:
                started.append((place, forms))
            elif place in removal.stays:
                named += 1
                kept |= forms
            else:
                faults.add(Fault.NAMES_ITEM, place)
        # The kept sensitivity classes stand under the names by which something that stays refers to the item.
        faults.add(Fault.NAMES_ITEM, *(place for place, forms in started if not forms <= kept))
    faults.check()
    record.kept = sorted(record.of("form", form) for form in kept)
    return Proof(files, rows, named)


def _all_files(folders: Folders) -> Iterator[tuple[Place, Path]]:
    inside = folders.state.resolve() if folders.host is not None and folders.state.is_relative_to(folders.host) else None
    for tree, root in folders.trees():
        for name, entry in cell_remove_carry.walk(root, inside if tree is Tree.HOST else None):
            if not entry.is_dir(follow_symlinks=False):
                yield Place(tree, name), Path(entry.path)


def _compare(
    target: Folders, record: Record, faults: _Faults, *, without: frozenset[str] = frozenset(),
) -> tuple[int, int]:
    """Look for each recorded file and table in the copy, and for each file and table of the copy in the record."""
    seen, tables = set(), {}
    roots = dict(target.trees())
    for place, path in _all_files(target):
        name = record.place(place)
        seen.add(name)
        if name not in record.files:
            faults.add(Fault.ITEM_BACK if name in record.gone else Fault.FILE_ADDED, place)
        elif record.files[name] != _file(record, place, path):
            faults.add(Fault.FILE_CHANGED, place)
        if _has_rows(place, path):
            rows = cell_remove_carry.rows_that_stay(roots[place.tree], place, Removal(pages=frozenset()))
            found = _sums(record, rows)
            tables.update(found)
            faults.add(Fault.ROWS_DIFFER, *(
                Place(place.tree, place.path, table) for table, name in _tables(record, place, path)
                if found.get(name) != record.tables.get(name)))
    if record.files.keys() - seen - without:
        faults.add(Fault.FILE_MISSING, Place(Tree.VAULT, ""))
    if tables.keys() ^ record.tables.keys() - without:
        faults.add(Fault.ROWS_DIFFER, Place(Tree.STATE, ""))
    return len(seen), sum(int(count) for count, _total in tables.values())


def _tables(record: Record, place: Place, path: Path) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(at_rest(path), uri=True)) as conn:
        return [(name, record.of(place.tree, place.path, name)) for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND substr(name, 1, 7) <> 'sqlite_'")]


def _log_ends(path: Path) -> dict[str, int]:
    """The last row id of each table of the store that only grows."""
    with closing(sqlite3.connect(at_rest(path), uri=True)) as conn:
        plain = {name for (name,) in conn.execute("SELECT name FROM pragma_table_list WHERE schema = 'main' AND NOT wr")}
        return {table: conn.execute(f"SELECT COALESCE(max(rowid), 0) FROM {quoted(table)}").fetchone()[0]
                for table in sorted(plain & frozenset(schema.APPEND_ONLY_TABLES))}


def _check_restarted(source: Folders, target: Folders, faults: _Faults) -> None:
    """No kept class is lost, each object that the store mode owns is there, and a new row gets no number that an old one
    had."""
    old, new = source.state / _STORE.path, target.state / _STORE.path
    if not old.is_file() or not old.stat().st_size:
        return
    with (closing(sqlite3.connect(at_rest(old), uri=True)) as before,
          closing(sqlite3.connect(at_rest(new), uri=True)) as after):
        present = {name for (name,) in after.execute("SELECT name FROM sqlite_master")}
        if {name for (name,) in after.execute("SELECT name FROM store_mode_objects")} - present:
            faults.add(Fault.ROWS_DIFFER, Place(_STORE.tree, _STORE.path, "store_mode_objects"))
        # A later pass may have settled the spelling of a name, but the store was settled before it was copied.
        for table in (sensitivity_lineage.RETIRED, sensitivity_lineage.RETIRED_UNKNOWN):
            if set(before.execute(f"SELECT * FROM {table}")) - set(after.execute(f"SELECT * FROM {table}")):
                faults.add(Fault.ROWS_DIFFER, Place(_STORE.tree, _STORE.path, table))
        copied = {name for (name,) in after.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        counters = dict(after.execute("SELECT name, seq FROM sqlite_sequence"))
        faults.add(Fault.ROWS_DIFFER, *(
            Place(_STORE.tree, _STORE.path, name) for name, last in before.execute("SELECT name, seq FROM sqlite_sequence")
            if name in copied and counters.get(name, 0) < last))


def _check_joins(folders: Folders, faults: _Faults) -> None:
    """Each page and original of the store has its line in the manifest and its file, and each line has one of them. Equal
    counts could hide a wrong pair. A line of `identities` can name a part of a collection, which has no page; the sums of
    the rows and the search for names prove that table."""
    store = folders.state / _STORE.path
    if not store.is_file() or not store.stat().st_size:
        return

    def broken(table: str, paths: Iterable[str]) -> None:
        faults.add(Fault.JOIN_BROKEN, *(Place(_STORE.tree, _STORE.path, table, json.dumps([path])) for path in paths))

    with closing(sqlite3.connect(at_rest(store), uri=True)) as conn:
        # The file of a page can hold more than the page, such as its block of relationships. So the two digests can
        # differ, and the revision pairs them.
        manifest = {path: (digest, revision) for path, digest, revision in conn.execute(
            "SELECT path, sha256, revision FROM store_manifest")}
        held = {path for (path,) in conn.execute("SELECT path FROM store_held UNION SELECT path FROM store_projection_queue")}
        pages = {}
        for path, body, digest, size, revision in conn.execute("SELECT path, body, sha256, size, revision FROM store_pages"):
            pages[path] = revision
            if hashlib.sha256(body).hexdigest() != digest or len(body) != size:
                broken("store_pages", [path])
        binaries = dict(conn.execute("SELECT path, sha256 FROM store_binaries"))
    broken("store_pages", (path for path, revision in pages.items()
                           if path not in held and manifest.get(path, ("", None))[1] != revision))
    broken("store_binaries", (path for path, digest in binaries.items()
                              if path not in held and not _holds(folders.vault / path, digest)))
    broken("store_manifest", (path for path, (digest, _revision) in manifest.items()
                              if path not in held and not _holds(folders.vault / path, digest)))


def _holds(path: Path, digest: str) -> bool:
    return path.is_file() and cell_remove_carry.sha256_of(path) == digest


def _check_faces(source: Folders, target: Folders, removal: Removal, faults: _Faults) -> None:
    """No vector of a removed face is anywhere in the two files, unless a face that stays has the same one, and the sum of
    each group is the sum of the faces that the copy has."""
    gone = {place for place in removal.going if place.path == _INDEX.path and place.table == "faces"}
    if not gone:
        return
    nothing = Removal(pages=frozenset())
    removed, staying = set(), set()
    for place, values in cell_remove_carry.rows_that_stay(source.state, _INDEX, nothing):
        if place.table == "faces":
            (removed if place in gone else staying).add(blob(values["vector"]))
    nobody = np.zeros(len(next(iter(removed), b"")) // 4, dtype=np.float64), 0
    groups: dict[object, tuple[np.ndarray, int]] = {}
    for place, values in cell_remove_carry.rows_that_stay(target.state, _INDEX, nothing):
        if place.table == "faces":
            total, count = groups.get(values["group_id"], nobody)
            groups[values["group_id"]] = total + face_store.unpack_vector(blob(values["vector"])), count + 1
    touched = {place.row for place in removal.rows if place.table == "groups"}
    for database in (_INDEX, _PEOPLE):
        path = target.state / database.path
        if not path.is_file():
            continue
        raw = path.read_bytes()
        if any(vector in raw for vector in removed - staying):
            faults.add(Fault.FACE_LEFT, database)
        for place, values in cell_remove_carry.rows_that_stay(target.state, database, nothing):
            if place.table != "groups" or place.row not in touched:
                continue
            total, count = groups.get(values["id"], nobody)
            kept = face_store.unpack_vector(blob(values["centroid_sum"]))
            if values["face_count"] != count or not np.allclose(kept, total, atol=1e-3):
                faults.add(Fault.GROUP_DIFFERS, place)


# ------------------------------------------------------------------------------------------------------------ the search


def _naming(folders: Folders, names: Names, faults: _Faults) -> Iterator[tuple[Place, frozenset[str]]]:
    """Every place that names the item, with the names and phrases that it holds."""
    for place, path in _all_files(folders):
        forms = names.forms(f"{place.path}\n{os.readlink(path)}" if path.is_symlink() else place.path)
        if path.is_symlink():
            pass
        elif _has_rows(place, path):
            held: set[str] = set()
            for row, found in _rows_naming(place, path, names):
                held |= found
                yield row, found
            # A free page or an index can hold what no row holds.
            if names.forms_in_file(path) - held:
                faults.add(Fault.NAMES_ITEM, place)
        else:
            forms |= names.forms_in_file(path)
            if cell_remove_carry.is_database(path):
                forms |= _forms_of_a_sent_database(path, names)
        if forms:
            yield place, forms


def _rows_naming(place: Place, path: Path, names: Names) -> Iterator[tuple[Place, frozenset[str]]]:
    """The rows of every table, the ones that a text index keeps beside itself included. The text of a page counts for its
    file, which is where the owner was told of it."""
    with closing(sqlite3.connect(at_rest(path), uri=True)) as conn:
        conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
        kinds = conn.execute("SELECT name, wr FROM pragma_table_list WHERE schema = 'main' AND type IN ('table', 'shadow')")
        for table, bare in kinds.fetchall():
            found = conn.execute(f"SELECT {'NULL' if bare else 'rowid'}, * FROM {quoted(table)}")
            columns = [column[0] for column in found.description][1:]
            for row, *values in found:
                page: frozenset[str] = frozenset()
                other: frozenset[str] = frozenset()
                for column, value in zip(columns, values, strict=True):
                    if place == _STORE and (table, column) in cell_remove_carry.PAGE_TEXT:
                        page |= names.forms(value)
                    else:
                        other |= names.forms(value)
                if page:
                    yield Place(Tree.VAULT, str(values[columns.index("path")])), page
                if other:
                    key = json.dumps([row]) if not bare else _bare_key(conn, table, columns, values)
                    yield Place(place.tree, place.path, table, key), other


def _bare_key(conn: sqlite3.Connection, table: str, columns: list[str], values: list[object]) -> str:
    """The key of a row without a row id, written as the carry writes it."""
    keyed = [name for (name,) in conn.execute("SELECT name FROM pragma_table_info(?) WHERE pk ORDER BY pk", (table,))]
    parts = [values[columns.index(name)] for name in keyed]
    return json.dumps([part.hex().upper() if isinstance(part, bytes) else part for part in parts],
                      ensure_ascii=False, separators=(",", ":"))


def _forms_of_a_sent_database(path: Path, names: Names) -> frozenset[str]:
    """The names in the rows of a database that a person sent. A long value has gaps in the file's own bytes."""
    found: set[str] = set()
    try:
        for _row, forms in _rows_naming(Place(Tree.VAULT, ""), path, names):
            found |= forms
    except sqlite3.Error:
        pass  # Its bytes were searched, and the plan told the owner that nobody can read its rows.
    return frozenset(found)


# ------------------------------------------------------------------------------------------------------ the second proof


def _prove_built(state: Folders, record: Record) -> Proof:
    faults = _Faults()
    kept, gone, owners = set(record.kept), set(record.gone), set(record.owners)
    count = rows = named = 0
    with cell_remove_carry.layout_of(state.vault):
        seen = set()
        for place, path in _all_files(state):
            name = record.place(place)
            seen.add(name)
            count += 1
            if name in gone:
                faults.add(Fault.ITEM_BACK, place)
            elif name in owners and record.files[name] != _file(record, place, path):
                faults.add(Fault.FILE_CHANGED, place)
        if owners - seen:
            faults.add(Fault.FILE_MISSING, Place(Tree.VAULT, ""))
        rows = _check_store(state, record, faults)
        _check_joins(state, faults)
        for place, forms in _naming(state, record.names(), faults):
            named += 1
            if {record.of("form", form) for form in forms} - kept:
                faults.add(Fault.NAMES_ITEM, place)
    faults.check()
    return Proof(count, rows, named)


def _check_store(state: Folders, record: Record, faults: _Faults) -> int:
    """The rows that nobody may have changed, the work that the cell owes, and the replica that it published."""
    path = state.state / _STORE.path
    if not path.is_file() or not path.stat().st_size:
        return 0
    with closing(sqlite3.connect(at_rest(path), uri=True)) as conn:
        waits = [table for table in ("store_derivation_queue", "store_projection_queue") if conn.execute(
            f"SELECT EXISTS(SELECT 1 FROM {table})").fetchone()[0]]
        if conn.execute("SELECT EXISTS(SELECT 1 FROM projection_state WHERE state = 'pending')").fetchone()[0]:
            waits.append("projection_state")
        # Only a store that holds the pages has owner passes.
        if conn.execute(
            "SELECT EXISTS(SELECT 1 FROM store_mode WHERE id = 1 AND mode = ?) "
            "AND NOT EXISTS(SELECT 1 FROM store_meta WHERE key = ? AND value = '1')",
            (mode.STORE_MODE, sensitivity_lineage.READY),
        ).fetchone()[0]:
            waits.append(_SETTINGS)
    published = _published(state)
    if published is None and record.published:
        waits.append(_SETTINGS)
    faults.add(Fault.WORK_WAITS, *(Place(_STORE.tree, _STORE.path, table) for table in waits))
    if published is not None and not _holds(replica.replica_path(state.vault), published):
        faults.add(Fault.REPLICA_DIFFERS, _STORE)
    found: dict[str, list[int]] = {}
    for place, values in cell_remove_carry.rows_that_stay(state.state, _STORE, Removal(pages=frozenset())):
        last = record.logs.get(place.table)
        if place.table in _SETTLED or last is not None and json.loads(place.row)[0] <= last:
            _add(found.setdefault(place.table, [0, 0]), record, place, values)
    for table in _SETTLED | record.logs.keys():
        held = found.get(table, [0, 0])
        if record.tables.get(record.of(_STORE.tree, _STORE.path, table), ["0", "0"]) != [str(held[0]), f"{held[1]:x}"]:
            faults.add(Fault.ROWS_DIFFER, Place(_STORE.tree, _STORE.path, table))
    return sum(count for count, _total in found.values())


def places_of(faults: Mapping[Fault, Collection[Place]]) -> dict[str, int]:
    """The faults in counts, which is all that a log may show."""
    return {fault.value: len(places) for fault, places in faults.items()}
