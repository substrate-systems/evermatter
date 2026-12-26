"""The work that finishes the removal of a Source after its commit (OpenSpec remove-saved-source, D4).

The commit leaves a marker in the state ``purging``. A worker thread clears each place that the registries name: the
named steps of ``places.STEPS``, then each state file that ``state_registry`` finds. It writes every result to the
marker, so a stop loses nothing and the next start goes on. Each step can repeat.

The worker is a thread of its own, like the projector. Only a unit that needs the store runs on the store thread, one
short unit at a time (``Task.store``). A ``VACUUM``, or a media store on the network, would hold every save there.
"""

from __future__ import annotations

import importlib
import json
import logging
import shutil
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import sidecar_store, state_paths
from . import places, projector, removal, state_registry
from .projector import Runner

if TYPE_CHECKING:
    from ..collection_store.store_database import Connection
    from ..collection_store.writer import CollectionWriter
    from .removal import Marker

log = logging.getLogger(__name__)

#: The states of a place (D7).
REMOVED, REMAINING, UNKNOWN = "removed", "remaining", "unknown"

POLL_SECONDS = 1.0
#: A removal that waits is tried again after this long, and then after twice as long each time, up to the limit.
RETRY_SECONDS, RETRY_LIMIT_SECONDS = 1.0, 60.0
STOP_TIMEOUT_SECONDS = 15.0
#: How long a state file waits for another writer, and how long the copy of its log waits for a reader.
FILE_WAIT_MS = 5000

_WAITS_FOR_STORE = "the store is busy"
_IN_USE = "the file is in use"
_WAITS_FOR_READER = "a reader still holds its log"


class Unfinished(Exception):
    """The place still holds something, or nothing could tell. The worker tries again."""

    def __init__(self, reason: str, *, state: str = REMAINING) -> None:
        self.reason, self.state = reason, state
        super().__init__(reason)


@dataclass(slots=True)
class Task:
    """One removal and the way to its store, for the steps."""

    root: Path
    marker: Marker
    run: Runner
    stopped: Callable[[], bool] = field(default=lambda: False)

    @property
    def state_dir(self) -> Path:
        return state_paths.vault_state_dir(self.root)

    @property
    def pages(self) -> list[str]:
        return [path for path, _, _ in self.marker.work.get("pages", ())]

    @property
    def identities(self) -> list[str]:
        """The memory ids of the removed pages."""
        return [identity for _, _, identity in self.marker.work.get("pages", ()) if identity]

    @property
    def originals(self) -> list[tuple[str, str]]:
        return [(path, sha256) for path, sha256 in self.marker.work.get("originals", ())]

    @property
    def paths(self) -> list[str]:
        """Every path that the removal deleted."""
        return [*self.pages, *(path for path, _ in self.originals)]

    @property
    def rewritten(self) -> list[str]:
        """The pages that stay and lost copied text."""
        return list(self.marker.work.get("rewritten", ()))

    def read(self):
        """A read of the store, from any thread."""
        from ..collection_store import connection

        return connection.store_reader(connection.store_path(self.root))

    def store(self, work: Callable[[CollectionWriter], Any]) -> Any:
        """Run one short unit on the store thread, inside the vault boundary, and return its result."""
        result: list[Any] = []
        self.run(lambda writer: result.append(work(writer)))
        return result[0]

    def update(self, change: Callable[[dict[str, Any]], None], *, state: str | None = None) -> None:
        """Write to the marker's list of work."""

        def work(writer: CollectionWriter) -> None:
            with writer.handle.transaction(collection_free=True) as tx:
                self.update_in(tx, change, state=state)

        self.store(work)

    def update_in(self, tx: Connection, change: Callable[[dict[str, Any]], None], *, state: str | None = None) -> None:
        (text,) = tx.execute(f"SELECT work FROM {removal.MARKERS} WHERE id = ?", (self.marker.id,)).fetchone()  # noqa: S608
        held = json.loads(text)
        change(held)
        tx.execute(
            f"UPDATE {removal.MARKERS} SET work = ?, state = COALESCE(?, state) WHERE id = ?",  # noqa: S608
            (json.dumps(held, separators=(",", ":")), state, self.marker.id),
        )
        self.marker.work.clear()
        self.marker.work.update(held)

    def binds(self, conn: Connection) -> dict[str, str]:
        """The lists that the conditions of the registries name (``places``), as the store stands now."""
        removed = self.paths
        touched = list(dict.fromkeys((*removed, *self.rewritten)))
        held = {path for (path,) in conn.execute(
            "SELECT path FROM store_pages WHERE path IN (SELECT value FROM json_each(?1)) "
            "UNION SELECT path FROM store_binaries WHERE path IN (SELECT value FROM json_each(?1))",
            (json.dumps(touched),),
        )}
        held.update(_bound(conn, [path for path, _ in self.originals if path not in held]))
        free = [path for path in removed if path not in held]
        ids = self.identities
        lists = {"free": free, "touched": touched, "kept": sorted(held), "ids": ids, "names": [*ids, *free]}
        return {name: json.dumps(value) for name, value in lists.items()}


def _bound(conn: Connection, paths: list[str]) -> set[str]:
    """The originals among ``paths`` that a page files now. One in the pool has no record in the store."""
    from .. import originals

    if not paths:
        return set()
    companions = sorted({companion for rel in paths for companion in originals.companion_paths(rel)})
    return set(paths) & {originals.bound_path(json.loads(fields)) for (fields,) in conn.execute(
        "SELECT frontmatter_json FROM store_pages WHERE frontmatter_json IS NOT NULL "
        "AND path IN (SELECT value FROM json_each(?))", (json.dumps(companions),),
    )}


# ----------------------------------------------------------------------------------------------------- the worker


class Worker:
    """Finishes the removals of a store-mode vault. ``run_pass`` is the whole job and is what tests drive."""

    def __init__(self, vault_root: Path, *, run: Runner | None = None) -> None:
        self._root = Path(vault_root)
        self._run = run or projector.store_thread_runner(self._root, operation="source_removal")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        #: When an unfinished removal is tried again, and the wait that came before.
        self._retry: dict[int, tuple[float, float]] = {}

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="evermatter-source-removal", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = STOP_TIMEOUT_SECONDS) -> bool:
        """Stop after the unit in hand and wait for it, bounded. The marker keeps what is left."""
        self._stop.set()
        thread = self._thread
        if thread is None or thread is threading.current_thread():
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def _loop(self) -> None:
        failed = None
        while not self._stop.wait(POLL_SECONDS):
            try:
                self.run_pass()
                failed = None
            except Exception as error:  # noqa: BLE001 - a store that cannot answer now is asked again next pass
                if (failure := type(error).__name__) != failed:
                    log.warning("a pass over the removals failed: %s", failure, exc_info=True)
                    failed = failure

    def run_pass(self, *, retry_now: bool = False) -> bool:
        """Work on each unfinished removal that is due. Returns whether one is left."""
        with removal.reader(self._root) as conn:
            open_now = [] if conn is None else removal.markers(conn, state=removal.PURGING)
        left = False
        for marker in open_now:
            due, waited = self._retry.get(marker.id, (0.0, 0.0))
            if not retry_now and time.monotonic() < due:
                left = True
                continue
            if self._stop.is_set():
                return True
            if advance(Task(self._root, marker, self._run, self._stop.is_set)):
                self._retry.pop(marker.id, None)
                continue
            left = True
            wait = min(max(RETRY_SECONDS, waited * 2), RETRY_LIMIT_SECONDS)
            self._retry[marker.id] = (time.monotonic() + wait, wait)
        return left


def advance(task: Task) -> bool:
    """One pass over what a removal has left. Returns True once the removal is finished."""
    named = "pages" in task.marker.work
    for name, step in places.STEPS.items():
        if _done(task, name):
            continue
        waits = [places.STEPS[other].label for other in step.after if not _done(task, other)]
        if waits:
            _note(task, name, REMAINING, f"waits for {waits[0]}")
            continue
        _attempt(task, name, lambda step=step: _function(step)(task))
        if task.stopped():
            return False
    if named:
        _clear_files(task)
        # Only a copy in a media store that is away may wait: it needs no name of the Source.
        if task.stopped() or any(
            state != REMOVED and not (name == "replicas" and "copies" not in task.marker.work)
            for name, (state, _) in task.marker.work["places"].items()
        ):
            return False
        # A standby or a late writer can have read the Source before the commit, so look at each file once more.
        _clear_files(task, again=True)
        if any(state != REMOVED for name, (state, _) in task.marker.work["places"].items() if name != "replicas"):
            return False
        task.update(_forget_names)
    if not _done(task, "replicas"):
        return False
    task.update(lambda work: None, state=removal.REMOVED)
    log.info("the removal of a Source is finished")
    return True


def _forget_names(work: dict[str, Any]) -> None:
    for name in work.keys() - _KEPT_WORK:
        del work[name]
    work["cleaned"] = time.time()


#: What stays on the list of work at the end: states, the copies in media stores that could not be deleted, the memory
#: ids of the pages that cite the Source, and when its text was cleaned out.
_KEPT_WORK = {"places", "versions", "kept", "citing", "cleaned"}  # nosemgrep: ep-word-set -- keys of this module's own JSON


def _done(task: Task, name: str) -> bool:
    return task.marker.work["places"].get(name, (None,))[0] == REMOVED


def _function(step: places.Work) -> Callable[[Task], None]:
    module, _, name = step.run.partition(":")
    return getattr(importlib.import_module(f".{module}", __package__), name)


def _attempt(task: Task, name: str, work: Callable[[], None]) -> None:
    state, reason = outcome(work)
    _note(task, name, state, reason)


def outcome(work: Callable[[], object]) -> tuple[str, str | None]:
    """The state in which ``work`` left its place. Work that raises left it open."""
    try:
        work()
    except Unfinished as left:
        return left.state, left.reason
    except (projector.BoundaryBusy, projector.StoreNotServed):
        return REMAINING, _WAITS_FOR_STORE
    except sqlite3.OperationalError as error:
        if getattr(error, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return REMAINING, _IN_USE
        log.warning("a removal could not check a place", exc_info=True)
        return UNKNOWN, f"the check failed ({type(error).__name__})"
    except Exception as error:  # noqa: BLE001 - one broken place must not keep the others from their work
        log.warning("a removal could not check a place", exc_info=True)
        return UNKNOWN, f"the check failed ({type(error).__name__})"
    return REMOVED, None


def _note(task: Task, name: str, state: str, reason: str | None) -> None:
    if task.marker.work["places"].get(name) != [state, reason]:
        task.update(lambda work: work["places"].__setitem__(name, [state, reason]))


# ----------------------------------------------------------------------------------------------- the state files


def _clear_files(task: Task, *, again: bool = False) -> None:
    """Clear each state file that no named step clears. ``again`` looks a second time at what is already clear."""
    worst: dict[str, list[str | None]] = {}
    for key, path in found(task.state_dir):
        entry = state_registry.STATE[key]
        if _done(task, key) and not again:
            continue
        if isinstance(entry, places.Database):
            if entry.step is not None:
                continue
            state, reason = outcome(lambda path=path, entry=entry: clear_database(task, path, entry, again=again))
        elif isinstance(entry.removal, places.Whole):
            state, reason = outcome(lambda path=path, entry=entry: _delete(task, path, entry.removal))
        else:
            continue
        # Several files can share one entry. Its state is the state of the file that is furthest from clear.
        if key not in worst or _ORDER.index(state) > _ORDER.index(worst[key][0]):
            worst[key] = [state, reason]
        if task.stopped():
            worst[key] = [REMAINING, "the service stopped"]
            break
    changed = {key: result for key, result in worst.items() if task.marker.work["places"].get(key) != result}
    if changed:
        task.update(lambda work: work["places"].update(changed))


_ORDER = (REMOVED, REMAINING, UNKNOWN)


def found(directory: Path) -> Iterator[tuple[str, Path]]:
    """Each place of the state folder that an entry names, once, as the entry's key and its path."""
    seen = set()
    for relative, path in state_registry.walk(directory):
        key = state_registry.entry_of(relative)
        own = path.with_name(state_registry.database_name(path.name)) if not relative.endswith("/") else path
        if key is not None and own not in seen:
            seen.add(own)
            yield key, own


def clear_database(
    task: Task, path: Path, entry: places.Database, *, again: bool = False,
    before: Callable[[sqlite3.Connection, Mapping[str, str]], None] | None = None,
) -> None:
    """Delete the rows that the entry names in one transaction, write each full-text index again without the deleted
    words, and empty the log. With ``again`` a file in which nothing was found keeps its index as it is. ``before``
    can refuse under the write lock."""
    if not path.is_file():
        return
    with closing(_open(path)) as conn:
        tables = table_kinds(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            # The store is read after this lock, so a new page at a removed path is never taken for the removed one.
            with task.read() as store:
                binds = task.binds(store)
            if before is not None:
                before(conn, binds)
            taken = delete_rows(conn, entry, tables, binds)
            if taken or not again:
                optimize(conn, tables)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        if entry.vacuum and (taken or not again):
            conn.execute("VACUUM")
        check(conn, entry, binds)
        truncate(conn)


def _open(path: Path) -> sqlite3.Connection:
    """A writing connection to a state file that is there. It never makes the file."""
    conn = sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, isolation_level=None)
    try:
        conn.execute(f"PRAGMA busy_timeout={FILE_WAIT_MS}")
        sidecar_store.overwrite_deleted(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def table_kinds(conn: Connection | sqlite3.Connection) -> dict[str, str]:
    return {name: kind for schema, name, kind, *_ in conn.execute("PRAGMA table_list") if schema == "main"}


def full_text(tables: Mapping[str, str]) -> list[str]:
    """The FTS5 indexes among the tables. Only FTS5 gives a virtual table this pair of shadow tables."""
    return [name for name, kind in tables.items()
            if kind == "virtual" and f"{name}_idx" in tables and f"{name}_docsize" in tables]


def optimize(conn: sqlite3.Connection, tables: Mapping[str, str]) -> None:
    for index in full_text(tables):
        conn.execute(f'INSERT INTO "{index}"("{index}") VALUES (\'optimize\')')  # noqa: S608 - a name of the schema


def delete_rows(
    conn: sqlite3.Connection, entry: places.Database, tables: Mapping[str, str], binds: Mapping[str, str],
) -> int:
    """Delete the rows that the entry names, inside the caller's transaction. Returns how many went."""
    taken = 0
    for table, how in entry.tables.items():
        if isinstance(how, places.Rows) and table in tables:
            taken += conn.execute(f'DELETE FROM "{table}" WHERE {how.where}', dict(binds)).rowcount  # noqa: S608
    if taken and "meta" in tables and conn.execute("SELECT 1 FROM meta WHERE key = 'generation'").fetchone():
        # The service's caches of this file, and a rebuild of it that is under way, hold rows of the earlier generation.
        sidecar_store.bump_meta(conn, "generation")
    return taken


def check(conn: Connection | sqlite3.Connection, entry: places.Database, binds: Mapping[str, str]) -> None:
    """Read that no row of a removed page is left. A page that stays can have its new rows already."""
    tables = table_kinds(conn)
    left = {**binds, "touched": binds["free"]}
    for table, how in entry.tables.items():
        if isinstance(how, places.Rows) and not how.behind and table in tables and conn.execute(
            f'SELECT 1 FROM "{table}" WHERE {how.where} LIMIT 1', left,  # noqa: S608 - the registry's own text
        ).fetchone():
            raise Unfinished(f"rows are left in {table}")


def truncate(conn: sqlite3.Connection) -> None:
    """Copy the write-ahead log into the file and empty it. It waits for readers, up to the connection's timeout."""
    busy, _, _ = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if busy:
        raise Unfinished(_WAITS_FOR_READER)


def _delete(task: Task, path: Path, how: places.Whole) -> None:
    if how.named:
        with task.read() as store:
            names = json.loads(task.binds(store)["names"])
        held = path.read_bytes()
        # A JSON file can hold a name with its other letters written as escapes.
        if not any(name.encode() in held or json.dumps(name)[1:-1].encode() in held for name in names):
            return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
        return
    for companion in state_registry.COMPANIONS:
        path.with_name(path.name + companion).unlink(missing_ok=True)
    path.unlink(missing_ok=True)


# ----------------------------------------------------------------------------------------- what the reply reads


#: Why a copy in a media store stays (``removal_replicas``).
_KEPT_COPY = {
    "no_delete": "Evermatter cannot delete in this store",
    "collected": "the store deletes it once no backup names it",
    "given_up": "the owner gave this store up",
}


@dataclass(frozen=True, slots=True)
class Place:
    """One place in the reply: where, its state (D7), why it is not `removed`, and how the owner deletes a copy.

    ``kept`` is a copy that removal leaves alone, and ``ends`` is when it ends by itself. The vault's backups copy a
    place that is ``backed_up`` again and again.
    """

    label: str
    state: str
    reason: str | None = None
    delete: str | None = None
    kept: bool = False
    ends: float | None = None
    backed_up: bool = False


def places_of(root: Path, marker: Marker) -> list[Place]:
    """Each place of a removal with its state, the kept copies included, as the state folder stands now."""
    results = marker.work["places"]
    by_label: dict[str, Place] = {}

    def add(place: Place) -> None:
        held = by_label.get(place.label)
        if held is None or _ORDER.index(place.state) > _ORDER.index(held.state):
            by_label[place.label] = place

    for name, step in places.STEPS.items():
        state, reason = results.get(name, (REMAINING, "the work has not reached it"))
        add(Place(step.label, state, reason))
    for key, entry in state_registry.STATE.items():
        if key in results:
            add(Place(entry.label, *results[key]))
    for store, name, why in marker.work.get("kept", ()):
        add(Place(f"the copy in the media store {store}", REMAINING, _KEPT_COPY[why], f"delete the object {name} there",
                  kept=True))
    for place in kept_copies(root, marker.removed_at, marker.work.get("cleaned")):
        add(place)
    for relative in state_registry.unnamed(state_paths.vault_state_dir(root)):
        add(Place(relative, UNKNOWN, "this release has no entry for it"))
    return list(by_label.values())


def kept_copies(root: Path, removed_at: float, cleaned: float | None = None) -> Iterator[Place]:
    """The copies on this machine that removal leaves alone, as the registries say and the disk stands now."""
    from .. import reserved_paths

    directory = state_paths.vault_state_dir(root)
    backed_up = {descriptor.id for descriptor in reserved_paths.non_rebuildable_state_descriptors()}

    def place(entry: places.Files, how: places.Kept, *, held: bool = False) -> Place:
        return Place(entry.label, REMAINING, how.reason, how.delete, kept=True, backed_up=held)

    for key, path in found(directory):
        entry = state_registry.STATE[key]
        if isinstance(entry, places.Files) and isinstance(how := entry.removal, places.Kept):
            if how.renewed and cleaned is not None and not _older(path, cleaned):
                continue
            relative = path.relative_to(directory).as_posix()
            yield place(entry, how, held=reserved_paths.classify_logical(relative).descriptor_id in backed_up)
    for pattern, entry in state_registry.TEMPORARY.items():
        if isinstance(how := entry.removal, places.Kept) and any(
            _older(path, removed_at) for path in Path(tempfile.gettempdir()).glob(pattern)
        ):
            yield place(entry, how)


def _older(path: Path, moment: float) -> bool:
    """Whether the file was there at that moment. One made later cannot hold what was removed."""
    try:
        return path.lstat().st_mtime < moment
    except OSError:
        return False


def names_kept() -> list[str]:
    """The places that keep the name of a removed Source, as the steps and the registries say."""
    kept = dict.fromkeys(work.label for work in places.STEPS.values() if work.keeps_name)
    for entry in (*state_registry.STATE.values(), *state_registry.SERVICE.values(), *state_registry.LOGS.values()):
        hows = entry.tables.values() if isinstance(entry, places.Database) else (entry.removal,)
        if any(isinstance(how, places.Empty) and how.keeps_name for how in hows):
            kept[entry.label] = None
    return list(kept)
