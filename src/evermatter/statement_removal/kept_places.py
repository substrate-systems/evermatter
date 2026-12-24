"""Names every place that still holds the words and that this release leaves unchanged, with who can clean it.

It runs last, changes nothing and reads the same folders as the search. A place that another cleaner handles holds
no words by then; one that still does is named here too, so no place can hold them unnamed.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

from .. import (
    compiled_history,
    face_store,
    fold_leaf,
    media_engines,
    media_types,
    originals,
    privacy_log,
    reserved_paths,
    structured_collections,
    voice_profiles,
)
from ..collection_store import ownership
from ..collection_store.owner import _FOREIGN_PREFIX
from ..collection_store.preview import bound_writer, production_bound
from ..forget import folders
from ..governance.policy import governance_root
from ..trash_metadata import is_trash_path
from . import deletion, memory, replies
from .progress import Progress
from .report import KEPT_UNSHOWN, Outcome, named, stays
from .wordings import Wordings

_FACES, _VOICES = "faces_of_removed", "voices_of_removed"
_SQLITE_HEADER = b"SQLite format 3\x00"
_NO_CLEANER = "no cleaner of this release takes it out"
_UNREADABLE = "it could not be read, so nobody knows whether it holds the words"


def note_people(root: Path, original: str, progress: Progress) -> None:
    """Keep which faces a picture gave, and that a recording gave a voice, before the original and its rows go."""
    kind = media_types.media_type_for(original)
    if kind in media_types.VISUAL_KINDS and face_store.index_path(root).is_file() and face_store.people_path(root).is_file():
        with closing(face_store.connect_read_only(face_store.index_path(root))) as index:
            groups = [row[0] for row in index.execute("SELECT DISTINCT group_id FROM faces WHERE page = ?", (original,))]
        with closing(face_store.connect_read_only(face_store.people_path(root))) as people:
            persons = [row[0] for row in people.execute(
                "SELECT DISTINCT person_id FROM group_people WHERE group_id IN (SELECT value FROM json_each(?))",
                (json.dumps(groups),))]
        if persons:
            progress.put(_FACES, sorted({*progress.get(_FACES, ()), *persons}))
    if kind in media_engines.SPEECH_KINDS:
        progress.put(_VOICES, True)


def named_places(root: Path, wordings: Wordings, *, progress: Progress) -> list[Outcome]:
    """Every place that stays. The caller has run all cleaners before; `progress` is theirs."""
    root = Path(root)
    with privacy_log.withholding(wordings.holds):
        in_files: set[str] = set()
        return [
            *_people(root, wordings, progress.get(_FACES, ())),
            *_voices(root, wordings, bool(progress.get(_VOICES))),
            *_collections(root, wordings, in_files),
            *_files(root, wordings, in_files),
        ]


def _people(root: Path, wordings: Wordings, removed: Iterable[int]) -> Iterator[Outcome]:
    path = face_store.people_path(root)
    if not path.is_file():
        return
    with closing(face_store.connect_read_only(path)) as people:
        rows = people.execute("SELECT id, display_name FROM people ORDER BY id").fetchall()
    for person, name in rows:
        if wordings.holds(name) or person in set(removed):
            why = "its name holds the words" if wordings.holds(name) else "it may come from a removed picture"
            yield stays(f"face {person}", wordings.stand_in(name) or person in set(removed),
                         f"{why}; the person can delete it with manage_faces", {"name": name})


def _voices(root: Path, wordings: Wordings, removed: bool) -> Iterator[Outcome]:
    """A profile does not record its recordings, so after a removed recording each profile may come from it."""
    for profile in voice_profiles.list_profiles(voice_profiles.voice_profiles_path(root), vault_root=root):
        name = str(profile["name"])
        if wordings.holds(name) or removed:
            why = "its name holds the words" if wordings.holds(name) else "it may come from a removed recording"
            yield stays(f"voice {named(name, wordings)}", wordings.stand_in(name) or removed,
                         f"{why}; the person can delete it with the command remove-speaker", {"name": name})


def _collections(root: Path, wordings: Wordings, in_files: set[str]) -> Iterator[Outcome]:
    """Collections that still keep rows as files, and in every collection the names by which rows are found and read.

    The folders of the former go into ``in_files``: each is named once, with every file in it.
    """
    writer = bound_writer(root)
    proof = ownership.current(root, conn=None if writer is None else writer.connection,
                              private=writer is not None and not production_bound(root))
    unreadable: list[structured_collections.UnreadableManifest] = []
    as_files = structured_collections.discover_file_manifests(root, proof, lambda _path: True, unreadable)
    everything, others = structured_collections.discover_collections_with_errors(root, reject_duplicates=False)
    for path in sorted({manifest.path for manifest in (*unreadable, *others)}):
        folder = PurePosixPath(path).parent.as_posix()
        in_files.add(folder)
        found = [(file, deletion.read(root, file)) for file in deletion.tree(root, folder)]
        if any(wordings.in_name(file) or wordings.holds(data) for file, data in found):
            whole = any(wordings.stand_in_name(file) or wordings.stand_in(data) for file, data in found)
            yield stays(f"collection at {named(folder, wordings)}", whole,
                         "its description cannot be read, so its files stay; repair the description first")
    for manifest in as_files:
        files = _files_of(root, manifest)
        in_files.add(PurePosixPath(manifest.path).parent.as_posix())
        in_files.add(manifest.storage.source)
        if held := [data for path in files if wordings.holds(data := deletion.read(root, path))]:
            yield stays(f"collection {manifest.collection_id}", wordings.stand_in(held),
                         "it keeps its rows as files, which stay; move the collection into the record store first, "
                         "then remove the words from it")
    for manifest in {item.collection_id: item for item in (*as_files, *everything)}.values():
        name = f"collection {manifest.collection_id}"
        for field, texts in _names_of(manifest.schema.fields, wordings):
            yield stays(f"{name} field {field}", wordings.stand_in(texts),
                         "stored rows are read by this name or choice, so it stays")
        folder = PurePosixPath(manifest.path).parent.as_posix()
        if wordings.in_name(folder):
            yield stays(f"{name} folder", wordings.stand_in_name(folder),
                         "its rows are found by the folder's name, so it stays", {"folder": folder})
        for path in _files_of(root, manifest):
            leaf = PurePosixPath(path).name
            if wordings.in_name(leaf):
                yield stays(f"{name} file {named(path, wordings)}", wordings.stand_in_name(leaf),
                             "the file of a row keeps its name", {"file": path})


def _files_of(root: Path, manifest: structured_collections.CollectionManifest) -> list[str]:
    folder = PurePosixPath(manifest.path).parent
    return list(dict.fromkeys((manifest.path, *deletion.tree(root, manifest.storage.source),
                               *deletion.tree(root, folder.as_posix()))))


def _names_of(
    fields: Mapping[str, structured_collections.FieldSpec], wordings: Wordings, under: str = ""
) -> Iterator[tuple[str, list[str]]]:
    """Each field whose name or one of whose choices holds a wording, with those texts."""
    for name, spec in fields.items():
        place = f"{under}{named(name, wordings)}"
        choices = [choice for part in (spec, spec.items) if part is not None for choice in (*part.enum, *part.units)]
        if wordings.holds((name, choices)):
            yield place, [name, *choices]
        yield from _names_of(spec.properties, wordings, f"{place}.")
        if spec.items is not None:
            yield from _names_of(spec.items.properties, wordings, f"{place}.")


def _files(root: Path, wordings: Wordings, in_files: Collection[str]) -> Iterator[Outcome]:
    """Every file that a search reads and that no page, bin entry or saved original stands for."""
    # Named above by person, and row by row by the replies' own cleaner.
    spoken = {face_store.people_path(root), voice_profiles.voice_profiles_path(root)}
    ledger = Path(replies.store().path)
    places = folders.Places(root)
    for file in places.walk(frozenset(), lambda: None):
        in_memory = file.folder.role == folders.MEMORY
        if file.directory or not file.regular or file.path in spoken or (
            file.path.parent == ledger.parent and file.path.name.startswith(ledger.name)
        ) or in_memory and _stands_elsewhere(file.rel, in_files):
            continue
        place = named(file.rel, wordings) if in_memory else f"{file.folder.label}: {named(file.rel, wordings)}"
        held = _held(file, wordings)
        if held is None:
            yield Outcome(place, "stays", _UNREADABLE)
        elif held and not (in_memory and _saved_original(root, file.rel)):
            rebuilt = places.rank(file) == folders.LAST
            need = "it is built from what stays" if rebuilt else _need(root, file)
            if need == _NO_CLEANER and places.hidden(file):
                yield Outcome(place, "stays", f"{need}; {KEPT_UNSHOWN}")
            else:
                yield stays(place, _held(file, wordings, whole=True) is not False, need)


def _saved_original(root: Path, rel: str) -> bool:
    """Whether a companion page names this file as its original. Where none can be read, the file speaks for itself."""
    try:
        return originals.bound_companion(root, rel) is not None
    except (reserved_paths.ReservedPathLeafError, ValueError):
        return False


def _stands_elsewhere(rel: str, in_files: Collection[str]) -> bool:
    """Whether a file of the memory folder is a page, a page version, a bin entry, a saved original or a row."""
    return (
        rel.lower().endswith(".md") and not memory.is_activity_log(rel) and not fold_leaf.is_navigation(rel)
        or is_trash_path(rel) or rel.startswith(f"{compiled_history.history_root()}/")
        or media_types.media_type_for(rel) is not None
        or any(rel.startswith(f"{folder}/") for folder in in_files)
    )


def _need(root: Path, file: folders.File) -> str:
    curation = governance_root(root) / "curation"
    if file.path.is_relative_to(curation / "runs"):
        return "the name and the approval of a clean-up run come from its exact text, so the record stays"
    if file.path.is_relative_to(curation / "episodes") and _carries_plan(file.path):
        return "this recap journal carries the plan of a clean-up run, whose approval comes from its exact text"
    if file.path.is_relative_to(governance_root(root) / "events"):
        return "a permission receipt is part of the legal trail and is never changed"
    if file.path.name.startswith(_FOREIGN_PREFIX):
        return "this is the only record of what another computer wrote; the person can delete it once the conflict is settled"
    return _NO_CLEANER


def _carries_plan(path: Path) -> bool:
    try:
        return _has_key(json.loads(path.read_text("utf-8")), "plan_id")
    except (OSError, ValueError):
        return False


def _has_key(value: Any, key: str) -> bool:
    if isinstance(value, dict):
        return key in value or any(_has_key(item, key) for item in value.values())
    return isinstance(value, list) and any(_has_key(item, key) for item in value)


def _held(file: folders.File, wordings: Wordings, *, whole: bool = False) -> bool | None:
    """Whether a file's path or content holds a wording, or holds it as whole words; None where nobody can say."""
    if wordings.stand_in_name(file.rel) if whole else wordings.in_name(file.rel):
        return True
    try:
        with file.path.open("rb") as stream:
            database = stream.read(len(_SQLITE_HEADER)) == _SQLITE_HEADER
    except FileNotFoundError:
        return False
    except OSError:
        return None
    if database and whole:
        return _held_in_tables(file.path, wordings.stand_in)
    found = wordings.in_file(file.path, whole=whole)
    return found if found or not database else _held_in_tables(file.path, wordings.holds)


def _held_in_tables(path: Path, held: Callable[[Any], bool]) -> bool | None:
    """A long value spreads over several pages of its file, so the bytes alone can miss it."""
    try:
        with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
            tables = [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'")]
            return any(held(tuple(row)) for table in tables
                       for row in conn.execute('SELECT * FROM "{}"'.format(table.replace('"', '""'))))
    except sqlite3.Error:
        return None
