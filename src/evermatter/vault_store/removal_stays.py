"""What stays after the removal of a Source (OpenSpec remove-saved-source, D7).

The commit writes one list on the marker, ``stays``: each place that keeps content of the Source, or that can keep it
and that nothing here can check. An entry leaves the list only when its check finds nothing there. The plan, the
confirmation page and every reply read this list through ``look``, so none of them can say more than another.

An entry is ``{"kind": ..., "at": ...}`` with what its check needs. The kinds are a closed set, and ``_CHECKS`` holds the
check of each one. The marker keeps no path or title of the Source: ``where`` holds digests of the folders that its
pages and files lay in, so that a reply can leave out what lay in a folder that is closed now.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path, PurePosixPath
from sqlite3 import Connection
from typing import TYPE_CHECKING, Any

from .. import access, context_refs, memory_refs, state_paths
from ..governance import trusted_views
from . import places, removal, state_registry

if TYPE_CHECKING:
    from .removal import Confirmed

#: The states of a place (D7).
REMOVED, REMAINING, UNKNOWN = "removed", "remaining", "unknown"

#: The kinds of an entry. ``at`` is the digest of an original that another Source files, the folder of an import, the
#: id of a Records collection, nothing, the registry's key of a copy on this machine, or a media store and its object.
SHARED, STAGED, BACKUPS, COPY, REPLICA = "shared", "staged", "backups", "copy", "replica"
RECORDS = places.RECORDS

_DAY = 86400.0

Entry = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Place:
    """One place in the reply: where, its state (D7), why it is not `removed`, and how the owner deletes a copy.

    ``kept`` is a place that removal leaves alone. ``ends`` says when it ends, in place of the ordinary words. The
    vault's backups copy a place that is ``backed_up`` again and again.
    """

    label: str
    state: str
    reason: str | None = None
    delete: str | None = None
    kept: bool = False
    ends: str | None = None
    backed_up: bool = False


@dataclass(frozen=True, slots=True)
class Survey:
    """What a set holds and what stays of it, as the store and the disk stand before the commit."""

    #: The entries of the store, which the commit reads again (``in_store``), and those of the disk and the media stores.
    store: tuple[Entry, ...]
    disk: tuple[Entry, ...]
    #: The staged copies that go with the Source, because their import is done.
    staged: tuple[str, ...]
    #: The digest of each text and file of the set that a staged import can hold, with its size when it is known.
    contents: Mapping[str, int | None]
    #: The path and the digest of each original that a page of the set files, also of one that does not go because
    #: another page files the same path.
    files: tuple[tuple[str, str], ...]
    #: The memory id of each page of the set, by its path.
    identities: Mapping[str, str | None]
    #: The store, object and digest of each replica named by the set.
    replicas: tuple[tuple[str, str, str], ...]
    #: The folders that each page and file lay in (``seen``).
    where: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class View:
    """What a check reads, and for whom."""

    root: Path
    conn: Connection
    where: Mapping[str, Any]
    removed_at: float
    #: When the text was cleaned out of every other place, or None before that.
    cleaned: float | None
    #: Whether a path lies outside the closed folders, and the digests of those folders (``closed_now``). Both are
    #: empty for the work itself and for the page of the signed-in owner.
    opened: Callable[[str], bool] | None = None
    closed: frozenset[str] | None = frozenset()
    #: Before the removal: the path of each original by its digest, and the pages that go.
    names: Mapping[str, str] = field(default_factory=dict)
    going: frozenset[str] = frozenset()

    def sees(self, *digests: str) -> bool:
        return seen(self.where, digests, self.closed)


def look(view: View, entries: Iterable[Entry]) -> list[Place]:
    """Each entry that still keeps something, as a place of the reply. One that a closed folder hides is left out."""
    return [place for _, place in checked(view, entries)]


def checked(view: View, entries: Iterable[Entry]) -> Iterator[tuple[str, Place]]:
    """The visible places and their kinds, for both removal and service erasure."""
    for entry in entries:
        kind = entry["kind"]
        if (place := _CHECKS[kind](view, entry)) is not None:
            yield kind, place
        if kind == SHARED and entry.get("copies") and view.sees(entry["at"]) and not _keepers(view, entry["at"]):
            # The other filing can go without a removal. Then no work item exists for its replicas.
            from . import removal_replicas

            for copy in entry.get("copies", ()):
                replica = removal_replicas.stay(copy, removal_replicas.UNFILED)
                if (place := _replica(view, replica)) is not None:
                    yield REPLICA, place


# ------------------------------------------------------------------------------------------------------- the list


def survey(root: Path, conn: Connection, confirmed: Confirmed) -> Survey:
    """Read what the confirmed set holds, and find each place that keeps some of it after the removal."""
    from .. import originals, write_intake_removal
    from . import removal_replicas

    copies: dict[tuple[str, str, str], None] = {}
    files = dict.fromkeys(confirmed.originals.items())
    identities: dict[str, str | None] = {rel: identity for rel, (_, identity) in confirmed.parts.items()}
    contents: dict[str, int | None] = {sha256: None for sha256, _ in confirmed.parts.values()}
    #: What leads to each page and file: the digests of its names and of its content.
    about = {rel: {sha256, *removal.names_of(rel, identity)} for rel, (sha256, identity) in confirmed.parts.items()}
    for rel, body, fields, written, size in conn.execute(
        "SELECT p.path, p.body, p.frontmatter_json, m.sha256, m.size FROM json_each(?) j "  # noqa: S608 - trusted names
        f"CROSS JOIN {trusted_views.source(conn, 'store_pages')} p ON p.path = j.value "
        "LEFT JOIN store_manifest m ON m.path = p.path",
        (json.dumps(sorted(confirmed.pages)),),
    ):
        body, fields = bytes(body), json.loads(fields) if fields else {}
        own: dict[str, int | None] = {confirmed.pages[rel]: len(body)}
        if written is not None:
            own[written] = size
        if (payload := write_intake_removal.payload(rel, body)) is not None:
            own[payload.sha256] = payload.size
        # The file that an import made the page from. Its bytes can differ from the text, by its encoding for one.
        if originals.is_sha256(first := fields.get("original_sha256")):
            own[first] = fields.get("original_bytes") if isinstance(fields.get("original_bytes"), int) else None
        if (original := originals.binary_binding(fields)) is not None:
            own[original.sha256] = original.size
            files[original.path, original.sha256] = None
        copies.update(dict.fromkeys(removal_replicas.copies_named(fields, confirmed.originals)))
        contents.update((value, known) for value, known in own.items() if contents.get(value) is None)
        identities[rel] = memory_refs.read_identity(fields).id
        about[rel] = {*own, *removal.names_of(rel, identities[rel])}
    for rel, sha256 in files:
        contents.setdefault(sha256, None)
        about.setdefault(rel, set()).update((sha256, *removal.names_of(rel, None)))
    contents.update(conn.execute(
        "SELECT sha256, size FROM store_binaries WHERE sha256 IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted({sha256 for _, sha256 in files})),),
    ))
    folders: list[list[str]] = []
    of: dict[str, list[int]] = {}
    for rel, digests in about.items():
        for value in digests:
            of.setdefault(value, []).append(len(folders))
        folders.append(sorted(removal.digest(place) for place in access.places_above(root, rel)))
    removing = {*identities, *confirmed.originals}
    store = tuple(in_store(conn, files, identities, going=removing, replicas=copies))
    kept = {entry["at"] for entry in store if entry["kind"] == SHARED}
    staged_kept = {value for value, paths in removal.filing(conn, contents).items()
                   if any(path not in removing for path in paths)}
    going, staged_copies = imports(root, contents, staged_kept)
    disk = (*staged_copies, *kept_copies(root, time.time()),
            *removal_replicas.staying(root, [copy for copy in copies if copy[2] not in kept]))
    return Survey(store, disk, tuple(rel for rel, _ in going), contents, tuple(files), identities, tuple(copies),
                  {"folders": folders, "of": of})


def kept_copies(root: Path, now: float) -> Iterator[Entry]:
    """The copies that this service cannot delete, and its backups when there can be one."""
    from .. import vault_backup

    for key in _copies(root, now, None):
        yield {"kind": COPY, "at": key}
    if vault_backup.may_exist(Path(root).resolve()):
        yield {"kind": BACKUPS, "at": ""}


def imports(
    root: Path, contents: Mapping[str, int | None], kept: Collection[str], *, finished_cleaning: bool = False,
) -> tuple[list[tuple[str, str]], list[Entry]]:
    """The staged copies that go with the Source, with their digests, and an entry for each folder in which one stays.

    A copy goes once its import is done, unless ``kept`` names it as an original that another Source keeps.
    At the last check, any copy that is still there stays on the list.
    """
    going, staying = [], {}
    done: dict[str, bool] = {}
    for rel, value in staged(root, contents):
        folder = stage_of(rel)
        if folder not in done:
            done[folder] = import_done(root, folder)
        if done[folder] and value not in kept and not finished_cleaning:
            going.append((rel, value))
        else:
            staying.setdefault(folder, {})[value] = contents[value]
    return going, [{"kind": STAGED, "at": folder, "files": files} for folder, files in staying.items()]


def in_store(
    conn: Connection, files: Iterable[tuple[str, str]], identities: Mapping[str, str | None], *,
    going: Iterable[str] = (), replicas: Iterable[tuple[str, str, str]] = (),
) -> Iterator[Entry]:
    """The originals among ``files`` that a page outside ``going`` files too, and the Records rows that cite one of the
    pages. ``identities`` are the memory ids of these pages, whose rows the commit has deleted already."""
    yield from shared(conn, (sha256 for _, sha256 in files), going=going, replicas=replicas)
    for collection, rows in _citing_rows(conn, identities).items():
        yield {"kind": RECORDS, "at": collection, "rows": {name: sorted(ids) for name, ids in rows.items()}}


def shared(conn: Connection, digests: Iterable[str], *, going: Iterable[str] = (),
           replicas: Iterable[tuple[str, str, str]] = ()) -> Iterator[Entry]:
    """An entry for each original that another Source files, including its replicas."""
    out = set(going)
    copies: dict[str, list[list[str]]] = {}
    for store, name, value in replicas:
        copies.setdefault(value, []).append([store, name, value])
    for value, paths in removal.filing(conn, digests).items():
        if any(path not in out for path in paths):
            yield {"kind": SHARED, "at": value, "copies": copies.get(value, [])}


def _citing_rows(conn: Connection, identities: Mapping[str, str | None]) -> dict[str, dict[str, set[int]]]:
    """The rows that name one of these pages as a source, in any version, or link to one: by collection and by page."""
    from .. import structured_collections
    from ..collection_store import reference_index
    from ..kbdir import managed_relative

    names: dict[str, str] = {}
    links: dict[str, str] = {}
    for rel, identity in identities.items():
        page = removal.path_digest(rel)
        names.update((form, page) for path in (rel, managed_relative(rel)) for form in (path, path.removesuffix(".md")))
        if identity is not None:
            reference = memory_refs.memory_ref(identity)
            match = reference_index.link_match(reference)
            assert match is not None
            names |= {context_refs.stored(reference): page, context_refs.emitted(reference): page}
            links[match] = page
    wanted = json.dumps(sorted(names))
    cited = conn.execute(
        "SELECT row_id, canonical_ref FROM version_source_bindings WHERE canonical_ref IN (SELECT value FROM json_each(?1)) "
        # A version from before the bindings has only the names as they were written, which can be a path or a unit.
        "UNION SELECT row_id, name FROM (SELECT row_id, substr(source_ref, 1, instr(source_ref || '#', '#') - 1) AS name "
        "FROM item_sources) WHERE name IN (SELECT value FROM json_each(?1)) "
        "UNION SELECT r.row_id, r.match FROM item_references r JOIN item_reference_state s "
        "ON s.collection_id = r.collection_id AND s.field_path = r.field_path AND s.target_id = ?2 "
        "WHERE r.match IN (SELECT value FROM json_each(?3))",
        (wanted, structured_collections.LINK_TARGET, json.dumps(sorted(links))),
    ).fetchall()
    # A collection that is new, restored or changed has rows that the index of links does not hold yet.
    cited += reference_index.links_not_built(conn, links)
    names.update(links)
    of = dict(conn.execute("SELECT row_id, collection_id FROM item_rows WHERE row_id IN (SELECT value FROM json_each(?))",
                           (json.dumps(sorted({row for row, _ in cited})),)))
    found: dict[str, dict[str, set[int]]] = {}
    for row, name in cited:
        if row in of:
            found.setdefault(of[row], {}).setdefault(names[name], set()).add(row)
    return found


def key(entry: Entry) -> tuple[str, str]:
    """The identity of a place on the list, independent of the last check's result."""
    return entry["kind"], json.dumps(entry["at"])


# ----------------------------------------------------------------------------------------------------- closed folders


def closed_now(root: Path) -> frozenset[str] | None:
    """The digests of the folders that the access file closes, or None while it closes everything."""
    closed = access.closed_places(root)
    return None if closed is None else frozenset(map(removal.digest, closed))


def seen(where: Mapping[str, Any], digests: Iterable[str], closed: frozenset[str] | None) -> bool:
    """Whether a removed page or file that one of ``digests`` names lay outside each folder that is closed now."""
    if not closed:
        return closed is not None
    return any(closed.isdisjoint(where["folders"][number])
               for value in digests for number in where["of"].get(value, ()))


# --------------------------------------------------------------------------------------------------------- the checks


def _shared(view: View, entry: Entry) -> Place | None:
    """Another Source's original, or the bytes left on this machine after that Source goes."""
    value = entry["at"]
    if not view.sees(value):
        return None
    keepers = _keepers(view, value)
    if keepers and view.opened is not None and not (keepers := [path for path in keepers if view.opened(path)]):
        return None
    if value in view.names:
        label = f"the file {view.names[value]}"
    else:
        label = "a file of the Source"
    if not keepers:
        return (Place(label, REMAINING, "no page files it now, but its bytes are still in the vault", kept=True)
                if _has_bytes(view.root, value) else None)
    label = f"{label}, which {keepers[0]} also keeps"
    if stores := sorted({store for store, _, _ in entry.get("copies", ())}):
        label = f"{label}, with replicas in {', '.join(stores)}"
    return Place(label, REMAINING, "another Source keeps the same file", "remove that Source too", kept=True)


def _keepers(view: View, value: str) -> list[str]:
    return [path for path in removal.filing(view.conn, (value,)).get(value, ()) if path not in view.going]


def _has_bytes(root: Path, value: str) -> bool:
    from .. import held_fs, original_fixity, original_pool

    if original_fixity.kept_path(root, value).exists():
        return True
    try:
        with original_pool.open_object(root, value, None):
            return True
    except held_fs.HeldFsError as error:
        return error.code != "MISSING"


def _staged(view: View, entry: Entry) -> Place | None:
    """A staged copy that belongs to the owner, waits for filing, or shares its original."""
    folder = entry["at"]
    label = f"the import folder {folder}"
    if view.opened is not None and not view.opened(folder):
        return None
    try:
        digests = {value for rel, value in staged(view.root, entry["files"], folder)
                   if view.sees(value) and (view.opened is None or view.opened(rel))}
    except OSError:
        if not any(view.sees(value) for value in entry["files"]):
            return None
        return Place(label, UNKNOWN, "Evermatter could not read the folder", kept=True)
    if not digests:
        return None
    registered, done = _import_status(view.root, folder)
    if done:
        other = next((path for paths in removal.filing(view.conn, digests).values() for path in paths
                      if path not in view.going and (view.opened is None or view.opened(path))), None)
        reason = "it still holds a staged copy" if other is None else f"another Source, {other}, uses the same original"
        return Place(label, REMAINING, reason, "delete the staged copy there", kept=True)
    if registered:
        return Place(label, REMAINING, "it holds a copy of the Source in an open import, and the copy stays when that import ends",
                     "delete the staged copy there", kept=True)
    return Place(label, REMAINING, "it holds a copy in a folder that belongs to you",
                 "delete the staged copy there", kept=True)


def staged(root: Path, contents: Mapping[str, int | None], folder: str | None = None) -> Iterator[tuple[str, str]]:
    """Each file of the staged imports, or of one ``folder`` of them, that holds one of ``contents``: its path and its
    digest. A file of the right size that cannot be read counts as a copy."""
    from ..import_stage import STAGE_DIR

    def unreadable(error: OSError) -> None:
        if not isinstance(error, FileNotFoundError):
            raise error

    for directory, folders, names in os.walk(Path(root) / (folder or STAGE_DIR), onerror=unreadable):
        folders[:] = [] if folder == STAGE_DIR else sorted(folders)
        for name in sorted(names):
            path = Path(directory) / name
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            try:
                sized = [value for value, size in contents.items() if size is None or size == info.st_size]
                if not sized or not stat.S_ISREG(info.st_mode):
                    continue
                with path.open("rb") as stream:
                    value = hashlib.file_digest(stream, "sha256").hexdigest()
            except FileNotFoundError:
                continue
            except OSError:
                for value in sized:
                    yield path.relative_to(root).as_posix(), value
                continue
            if value in sized:
                yield path.relative_to(root).as_posix(), value


def stage_of(rel: str) -> str:
    """The folder of one import that holds the staged file ``rel``, or the folder of all of them for a loose file."""
    parts = PurePosixPath(rel).parts
    return "/".join(parts[:2] if len(parts) > 2 else parts[:1])


def import_done(root: Path, folder: str) -> bool:
    """Whether every file of the import in ``folder`` was filed. An import that nobody filed yet still needs its files,
    and a folder that no import made is the owner's."""
    return _import_status(root, folder)[1]


def _import_status(root: Path, folder: str) -> tuple[bool, bool]:
    """Whether an import owns the folder and whether it filed everything."""
    from .. import adoption_run, import_filing, import_stage, vault

    import_id = PurePosixPath(folder).name
    if not vault.is_import_id(import_id):
        return False, False
    registered = (import_stage.read_receipt(root, import_id) is not None
                  or import_filing.read_record(root, import_id) is not None)
    try:
        runs = adoption_run.AdoptionRunStore(root).runs_at(folder)
        return registered or bool(runs), adoption_run.filing_done(root, folder, runs)
    except adoption_run.AdoptionRunError:
        return registered, False


def _records(view: View, entry: Entry) -> Place | None:
    """The rows of one collection that cite the Source. They are the owner's own statements, so they stay as written."""
    from .. import vault

    rows = {row for page, ids in entry["rows"].items() if view.sees(page) for row in ids}
    paths = [path for (path,) in view.conn.execute(
        "SELECT view_path FROM item_rows WHERE collection_id = ? AND row_id IN (SELECT value FROM json_each(?))",
        (entry["at"], json.dumps(sorted(rows))),
    )]
    collection = view.conn.execute(
        "SELECT c.manifest_path, c.source_path, m.manifest_text FROM collections c JOIN collection_manifests m "
        "ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version WHERE c.collection_id = ?",
        (entry["at"],),
    ).fetchone()
    if view.opened is not None:
        if collection is None or not all(map(view.opened, collection[:2])):
            return None
        paths = [path for path in paths if path is None or view.opened(path)]
    if not paths:
        return None
    title = None if collection is None else vault.parse_frontmatter(collection[2])[0].get("title")
    cite = "1 row cites" if len(paths) == 1 else f"{len(paths)} rows cite"
    return Place(
        f"the Records collection “{title}”" if title else "a Records collection", REMAINING,
        f"{cite} the Source. What the rows say stays as written, and so do their earlier versions",
        "correct or retract the rows. Their history keeps what they said", kept=True,
    )


def _backups(view: View, entry: Entry) -> Place:
    """The vault's own backups. Nothing here reads them, so no date takes them off the list."""
    from .. import vault_backup

    place = Place("the backups of this vault", UNKNOWN,
                  "a backup can still hold a copy, and restoring it brings the Source back",
                  "delete the older backups with the backup tool", kept=True, ends="not checked")
    if view.cleaned is None:
        return replace(place, reason="a backup can still hold a copy, also one that is made during the cleaning, and "
                                     "restoring it brings the Source back")
    copied = [copy.label for copy in _copies(view.root, view.removed_at, view.cleaned).values() if copy.backed_up]
    if copied:
        # Each new backup takes the copy along, so no date can be given until the owner has deleted it.
        copied = " and ".join(dict.fromkeys(copied))
        return replace(place, reason=f"each new backup copies {copied}, and restoring one brings the Source back",
                       delete=f"first delete {copied}")
    try:
        config = vault_backup.load_config(Path(view.root).resolve())
    except vault_backup.ConfigError:
        config = None
    if config is None:
        return place
    # A backup made before the end of the cleaning still holds the text, so the date counts from that end.
    last = view.cleaned + _DAY * vault_backup.longest_kept_days(config)
    day = date.fromtimestamp(last).isoformat()
    drops = "drop" if last > time.time() else "would have dropped"
    return replace(place, ends=f"not checked; if backups run, the keep rules {drops} it by {day}")


def _copy(view: View, entry: Entry) -> Place | None:
    return _copies(view.root, view.removed_at, view.cleaned).get(entry["at"])


def _copies(root: Path, removed_at: float, cleaned: float | None) -> dict[str, Place]:
    """The copies on this machine that removal leaves alone, as the registries say and the disk stands now."""
    from .. import reserved_paths
    from .removal_work import found

    directory = state_paths.vault_state_dir(root)
    backed_up = {descriptor.id for descriptor in reserved_paths.non_rebuildable_state_descriptors()}
    copies: dict[str, Place] = {}

    def add(key: str, entry: places.Files, how: places.Kept, *, held: bool = False) -> None:
        if key not in copies or held:
            copies[key] = Place(entry.label, REMAINING, how.reason, how.delete, kept=True, backed_up=held)

    for key, path in found(directory):
        entry = state_registry.STATE[key]
        if isinstance(entry, places.Files) and isinstance(how := entry.removal, places.Kept):
            if how.renewed and cleaned is not None and not _older(path, cleaned):
                continue
            relative = path.relative_to(directory).as_posix()
            add(key, entry, how, held=reserved_paths.classify_logical(relative).descriptor_id in backed_up)
    for pattern, entry in state_registry.TEMPORARY.items():
        if isinstance(how := entry.removal, places.Kept) and any(
            _older(path, removed_at) for path in Path(tempfile.gettempdir()).glob(pattern)
        ):
            add(pattern, entry, how)
    return copies


def _older(path: Path, moment: float) -> bool:
    """Whether the file was there at that moment. One made later cannot hold what was removed."""
    try:
        return path.lstat().st_mtime < moment
    except OSError:
        return False


def _replica(view: View, entry: Entry) -> Place | None:
    """A copy whose absence the worker could not prove."""
    from . import removal_replicas

    if not view.sees(entry["of"]):
        return None
    store, name = entry["at"]
    if entry["why"] == removal_replicas.WAITING:
        return Place(f"the copy in the media store {store}", REMAINING, entry["why"])
    return Place(f"the copy in the media store {store}", REMAINING, entry["why"], f"delete the object {name} there",
                 kept=True)


_CHECKS: dict[str, Callable[[View, Entry], Place | None]] = {
    SHARED: _shared, STAGED: _staged, RECORDS: _records, BACKUPS: _backups, COPY: _copy, REPLICA: _replica,
}
