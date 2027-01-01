"""What a removal computes again from the state that stays (OpenSpec remove-item-from-cloud-cell, "What is carried").

A group of faces keeps the sum of its faces, and the sum of a group with one face is that face. So a group that loses a
face of the item gets the sum of the faces that stay. A collection that is emptied loses its summary pages and the copy
of its store in the vault, and the service makes both again from the new store at its first start. A save that goes is taken off
the counts of saves. The values go to the new disk in the one insert of the carry, so an old sum is never written there.
A video or picture of the item that the media store holds is released, as the service does when it drops a reference, so
that the collector of a later backup deletes it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterator, Mapping
from contextlib import closing
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from . import face_store, reserved_paths
from .cell_remove_carry import Folders, Place, Removal, at_rest, rows_that_stay
from .collection_store import replica, schema, table_copy
from .collection_store.connection import STORE_FILENAME
from .state_families import Tree

if TYPE_CHECKING:
    import numpy as np

#: New values of rows that stay, by column.
Values = Mapping[Place, Mapping[str, object]]

_STORE = Place(Tree.STATE, STORE_FILENAME)
_INDEX = Place(Tree.STATE, reserved_paths.FACE_INDEX_PATH)
_PEOPLE = Place(Tree.STATE, reserved_paths.FACE_PEOPLE_PATH)
_MEDIA = Place(Tree.STATE, ".media-jobs.sqlite")
_INTAKE = Place(Tree.STATE, ".write-intake.sqlite")
#: The tables of the store of saves that hold counts and nothing else.
# nosemgrep: ep-word-set -- table names that the schema of the store of saves fixes.
COUNTS = frozenset({"intake_receipt_counts", "intake_kept_totals", "intake_unknown_counts", "intake_admission_totals",
                     "intake_input_totals"})
#: What the store knows of the copy that it published. Without these rows the service publishes a new one.
# nosemgrep: ep-word-set -- keys that the store schema fixes.
_PUBLICATION = frozenset({
    schema.META_PUBLISHED_REPLICA_HEAD, schema.META_PUBLISHED_REPLICA_EPOCH, schema.META_PUBLISHED_INTENT_SHA256,
    schema.META_LAST_PUBLISHED_REPLICA_SHA256, schema.META_PENDING_REPLICA_PUBLICATION,
    schema.META_REPLICA_PUBLICATION_HELD, schema.META_ADOPTED_FOREIGN_REPLICA,
})


def face_groups(folders: Folders, gone: Collection[Place]) -> tuple[set[Place], dict[Place, dict[str, object]]]:
    """The group rows that go with the faces in `gone`, and the new sum of each group that stays with fewer faces.

    A named group keeps its name without a face, and then it has no direction. An unnamed one without a face goes.
    """
    faces = {place for place in gone if (place.path, place.table) == (_INDEX.path, "faces")}
    if not faces:
        return set(), {}
    sums: dict[object, tuple[np.ndarray, int]] = {}
    rows = list(_rows(folders, _INDEX, "faces"))
    groups = {values["group_id"] for place, values in rows if place in faces} - {None}
    for place, values in rows:
        if values["group_id"] in groups and place not in faces:
            vector = face_store.unpack_vector(blob(values["vector"]))
            total, count = sums.get(values["group_id"], (0, 0))
            sums[values["group_id"]] = total + vector, count + 1
    going: set[Place] = set()
    new: dict[Place, dict[str, object]] = {}
    for database in (_INDEX, _PEOPLE):
        if not (folders.state / database.path).is_file():
            continue
        for place, values in _rows(folders, database, "groups"):
            if values["id"] not in groups:
                continue
            if values["id"] in sums:
                total, count = sums[values["id"]]
                new[place] = {"centroid_sum": face_store.pack_vector(total), "face_count": count}
            elif database == _PEOPLE:
                new[place] = {"centroid_sum": bytes(len(blob(values["centroid_sum"]))), "face_count": 0}
            else:
                going.add(place)
        going |= {place for place, values in _rows(folders, database, "exclusions")
                  if Place(database.tree, database.path, "groups", json.dumps([values["group_id"]])) in going}
    for place, values in _rows(folders, _INDEX, "face_setting"):
        new[place] = {"generation": int(str(values["generation"])) + 1}
    return going, new


def emptied(folders: Folders, collections: Collection[str]) -> tuple[set[Place], dict[Place, dict[str, object]]]:
    """What the service makes again for these collections: the files and rows that go, and the rows that say so."""
    going: set[Place] = set()
    new: dict[Place, dict[str, object]] = {}
    for place, values in rows_that_stay(folders.state, _STORE, Removal(pages=frozenset())):
        if place.table == "projection_state" and values["kind"] == "summary" and values["collection_id"] in collections:
            page = Place(Tree.VAULT, str(values["path"]))
            if (folders.vault / page.path).is_file():
                going.add(page)
            new[place] = {"state": "pending", "published_row_version": None, "published_sha256": None,
                          "pending_row_version": values["pending_row_version"] or values["published_row_version"],
                          "pending_sha256": None, "stat_identity": None, "install_json": None}
        elif place.table == "store_meta" and values["key"] in _PUBLICATION:
            going.add(place)
    copy = replica.replica_path(folders.vault)
    if copy.is_file():
        going.add(Place(Tree.VAULT, PurePosixPath(copy.relative_to(folders.vault)).as_posix()))
    return going, new


def save_counts(folders: Folders, gone: Collection[Place]) -> tuple[set[Place], dict[Place, dict[str, object]]]:
    """The counts of accepted saves without the ones in `gone`. The store's own triggers count them, on a copy in memory
    that holds nothing but the counts and the rows that go, so this module knows no rule of them."""
    rows: dict[str, list[Place]] = {}
    for place in gone:
        if place.path == _INTAKE.path and place.tree is Tree.STATE and place.table:
            rows.setdefault(place.table, []).append(place)
    if not rows:
        return set(), {}
    with closing(sqlite3.connect(":memory:", uri=True)) as conn:
        conn.execute("ATTACH DATABASE ? AS live", (at_rest(folders.state / _INTAKE.path),))
        schema_of = conn.execute("SELECT type, name, sql FROM live.sqlite_master WHERE sql IS NOT NULL ORDER BY rowid").fetchall()
        tables = {name: sql for kind, name, sql in schema_of if kind == "table" and not name.startswith("sqlite_")}
        counts = COUNTS & tables.keys()
        for table, sql in tables.items():
            conn.execute(sql)
            if table in counts:
                table_copy.copy_rows(conn, table)
            elif table in rows:
                if table_copy.without_rowid(conn, table):
                    continue  # the aliases of a held file, which no count follows
                numbers = ",".join(str(int(json.loads(place.row)[0])) for place in rows[table])
                table_copy.copy_rows(conn, table, where=f"rowid IN ({numbers})")
        before = {table: _by_key(conn, table) for table in counts}
        if "intake_input_totals" in counts and "intake_input_preparations" in tables:
            # The service takes a removed preparation off the totals when it deletes the files, and the carry does both.
            conn.execute("UPDATE main.intake_input_totals SET "
                         "bytes = max(0, bytes - (SELECT COALESCE(SUM(bytes), 0) FROM main.intake_input_preparations)), "
                         "preparations = max(0, preparations - (SELECT COUNT(*) FROM main.intake_input_preparations))")
        for kind, _name, sql in schema_of:
            if kind == "trigger":
                conn.execute(sql)
        for table in sorted(rows.keys() - counts):
            conn.execute(f"DELETE FROM main.{table_copy.quoted(table)}")
        after = {table: _by_key(conn, table) for table in counts}
    going: set[Place] = set()
    new: dict[Place, dict[str, object]] = {}
    for table in counts:
        for key, values in before[table].items():
            place = Place(Tree.STATE, _INTAKE.path, table, json.dumps([key]))
            if key not in after[table]:
                going.add(place)
            elif after[table][key] != values:
                new[place] = {name: value for name, value in after[table][key].items() if value != values[name]}
    return going, new


def released_media(
    folders: Folders, pages: Collection[str], named: Collection[str],
) -> tuple[set[Place], dict[Place, dict[str, object]]]:
    """The protections that end with these files, and the new rows that release what the files have in the media store.
    `named` holds the names there that the pages give. The collector keeps a name that something that stays refers to."""
    gone, names = set(), set(named)
    last, table = 0, "media_releases"
    if (folders.state / _MEDIA.path).is_file():
        for place, values in rows_that_stay(folders.state, _MEDIA, Removal(pages=frozenset())):
            if place.table == "media_protections" and values["binary_rel"] in pages:
                gone.add(place)
                names.add(str(values["object"]))
        with closing(sqlite3.connect(at_rest(folders.state / _MEDIA.path), uri=True)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'").fetchone():
                found = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
                last = found[0] if found else 0
    return gone, {
        Place(Tree.STATE, _MEDIA.path, table, json.dumps([at])): {"id": at, "object": name}
        for at, name in enumerate(sorted(names), last + 1)}


def _by_key(conn: sqlite3.Connection, table: str) -> dict[int, dict[str, object]]:
    found = conn.execute(f"SELECT rowid, * FROM main.{table_copy.quoted(table)}")
    names = [column[0] for column in found.description][1:]
    return {row[0]: dict(zip(names, row[1:], strict=True)) for row in found}


def _rows(folders: Folders, database: Place, table: str) -> Iterator[tuple[Place, dict[str, object]]]:
    for place, values in rows_that_stay(folders.state, database, Removal(pages=frozenset())):
        if place.table == table:
            yield place, values


def blob(value: object) -> bytes:
    if not isinstance(value, bytes):
        raise TypeError("a face vector is no blob")
    return value
