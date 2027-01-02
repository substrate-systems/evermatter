"""Follow the commits of a second process in this process's caches.

A commit of this process tells its own caches what it changed (``batch.commit_batch``, ``derivation.committed``).
A commit of the save core, a second process, tells nobody here. Most caches need no telling: they are keyed by
the store's revision, a page's hash or the audit log. This module moves the others across the core's commits.

The first snapshot that shows an unfollowed commit moves what an answer can depend on, before it answers
(`notice`): the census of the names that a reply may have to withhold, the registries, the link resolvers and the
semantic corpus. The store thread looks once a turn (`look`), so it also follows a commit that nobody reads, and
then does the work that a save of this process leaves for after its reply (``StoreServer._follow_core``).

Every revision has to be accounted for: this process made it, or the core counted it (`core_witness`). A store
that holds any other one has a commit that nobody marked. What it changed is then not to be trusted to a cache,
so the caches start empty, and a page that it withheld is withheld from the next answer on.
In a vault whose processes pass the lease (`embedded_lease.shares_lease`) that is each save of another one.

The store thread follows its vault for as long as it serves the store (`begin`, `stop`), with a core or without,
and a core may commit only while it does (``save_door.serve``).
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from sqlite3 import Connection
from typing import TYPE_CHECKING, NamedTuple

from .. import embedded_lease
from ..collection_store import connection, core_witness
from ..vocabulary import registry as vocabulary_registry
from . import ownership, read, resident_catalogue

if TYPE_CHECKING:
    from ..due_state_queue import Points

log = logging.getLogger(__name__)

#: Revisions that one step accounts for. A store further ahead is treated as one with an unmarked commit.
_STEP = 65_536


@dataclass(frozen=True, slots=True)
class _Seen:
    """The store that these caches stand at."""

    #: The store file, since a window may put another one in its place whose numbers happen to fit.
    file: tuple[int, int]
    revision: int
    #: The core's counts (`core_witness.counts`).
    commits: int
    revisions: int


@dataclass(slots=True)
class _Followed:
    """How far this process followed one vault's store."""

    path: Path
    #: The revisions that this process made and no step accounted for yet.
    own: set[int]
    #: None until the first snapshot, whose store the caches of an earlier one may not know.
    seen: _Seen | None = None
    #: The last audit row whose path these caches know.
    point: int = 0
    #: Paths whose after-reply work the store thread still owes, and whether any foreign commit owes some.
    paths: dict[str, None] = field(default_factory=dict)
    owes: bool = False
    #: The page of each save of the core that Python's own save hands to the due state, once for each save (`_governed`).
    governed: list[str] = field(default_factory=list)
    #: Rows of the core whose due-state step is owed.
    rows: list[SavedRow] = field(default_factory=list)
    #: The last records transaction whose row these caches know.
    txn: int = 0
    #: How many of the core's commits handed their paths on. The start check covers what an earlier run left.
    handed: int = 0
    #: Whether the store thread still offers the due items of the last look (`offered`).
    offering: bool = False
    #: Whether ``paths`` holds one that another process wrote.
    theirs: bool = False
    #: Whether a core served at the last look, so one that is gone since may have left a commit.
    served: bool = False
    #: Held while one thread follows, so no other answers before the caches stand at the commit that it read.
    lock: threading.RLock = field(default_factory=threading.RLock)
    #: Following reads the store too, and those reads must not follow again.
    busy: bool = False


_FOLLOWED: dict[Path, _Followed] = {}


def begin(vault_root: Path) -> None:
    """Follow this vault's store from its present state."""
    root = Path(vault_root).resolve()
    path = connection.store_path(root).resolve()
    # The ledger first: a commit between the two is then known as this process's own.
    _FOLLOWED[root] = _Followed(path, core_witness.follow(path))
    try:
        with read.snapshot(root, join_request=False):
            pass  # its `notice` takes the present state
    except Exception:  # noqa: BLE001 - a store that cannot be read yet is taken at its first snapshot
        log.debug("the store of %s is followed from its first snapshot", root, exc_info=True)


def stop(vault_root: Path) -> None:
    """Forget the vault, whose store this process no longer serves."""
    followed = _FOLLOWED.pop(Path(vault_root).resolve(), None)
    if followed is not None:
        core_witness.unfollow(followed.path)


def active(vault_root: Path) -> bool:
    """Whether this process follows the store, so that another process may commit to it."""
    return Path(vault_root).resolve() in _FOLLOWED


def notice(vault_root: Path, conn: Connection, revision: int) -> None:
    """Move this process's caches to the commits that ``conn``'s transaction, at ``revision``, sees."""
    if not _FOLLOWED:
        return
    followed = _FOLLOWED.get(vault_root) or _FOLLOWED.get(Path(vault_root).resolve())
    if followed is None:
        return
    try:
        now = _Seen(connection._file_identity(followed.path), revision, *core_witness.counts(conn))
    except (OSError, core_witness.WitnessUnreadable):
        # The count is lost, so every snapshot starts from caches that hold nothing.
        _drop(vault_root)
        return
    if _holds(followed.seen, now):
        return
    with followed.lock:
        seen = followed.seen
        if followed.busy or _holds(seen, now):
            return
        followed.busy = True
        try:
            marked = _accounted(followed, now)
            point = read.audit_point(conn)
            if not marked:
                _drop(vault_root)
                if seen is not None and seen.file == now.file and not embedded_lease.shares_lease():
                    log.warning("a commit to the store of %s carries no mark of the save core, so its caches start "
                                "again (revision %d after %d)", vault_root, now.revision, seen.revision)
            foreign = seen is not None and (not marked or now.commits > seen.commits)
            if seen is None:
                followed.handed = now.commits
            if foreign:
                _follow(Path(vault_root), conn, revision, followed, marked=marked)
                _follow_rows(conn, followed)
                followed.governed += _governed(conn, seen, now)
            followed.txn = connection.pin_commit(conn)  # this process's own rows owe nothing here
            for made in tuple(followed.own):
                if made <= now.revision:
                    followed.own.discard(made)
            followed.point, followed.seen, followed.owes = max(point, followed.point), now, followed.owes or foreign
        finally:
            followed.busy = False
    if not foreign:
        return
    from ..collection_store import runtime
    from . import derivation

    # A foreign commit may leave intents, which this process's store thread derives.
    derivation.owe(Path(vault_root).resolve())
    runtime.wake_store_thread(vault_root)


def _holds(seen: _Seen | None, now: _Seen) -> bool:
    """Whether caches at ``seen`` hold what a snapshot at ``now`` reads. An older snapshot reads less of it."""
    return (seen is not None and now.file == seen.file and now.revision <= seen.revision
            and now.commits <= seen.commits)


def _accounted(followed: _Followed, now: _Seen) -> bool:
    """Whether this process or the core made every revision between the last step and ``now``."""
    seen = followed.seen
    if seen is None or now.file != seen.file:
        return False
    counted, moved = now.revisions - seen.revisions, now.revision - seen.revision
    if not 0 <= counted <= now.commits - seen.commits or not 0 <= moved <= _STEP:
        return False
    own = followed.own
    return counted + sum(made in own for made in range(seen.revision + 1, now.revision + 1)) == moved


class SavedRow(NamedTuple):
    collection: str
    transition: str
    manifest_written: bool


class Owed(NamedTuple):
    """What the core's commits leave to the store thread."""

    #: The paths whose after-reply work the caller hands on next.
    paths: tuple[str, ...]
    #: The page that each save counts as, one for each save that has one.
    governed: tuple[str, ...]
    #: The rows whose due-state step the caller does.
    rows: tuple[SavedRow, ...]
    #: The store's point pair at a snapshot whose commits they all come from. A later one would cover a commit still owed.
    points: Points


def look(vault_root: Path) -> Owed | None:
    """On the store thread: follow what the store holds now, and give what it owes, or None.

    The caller says when it offered the due items (`offered`).
    """
    from .. import due_state_queue, save_door

    followed = _FOLLOWED.get(vault_root)
    serving = save_door.serving(vault_root)
    if followed is None or not (followed.owes or followed.served or serving):
        return None
    with read.snapshot(vault_root, join_request=False) as view:
        points = due_state_queue.points_at(view.connection) if followed.owes else None
    followed.served = serving
    if points is None:
        return None
    with followed.lock:
        # Beside a commit that saved no page, such as an exported pack, only pages of this process can stand here, and it
        # offers what they owe itself.
        paths = tuple(followed.paths) if followed.theirs else ()
        owed = Owed(paths, tuple(followed.governed), tuple(followed.rows), points)
        followed.paths, followed.governed, followed.rows, followed.owes = {}, [], [], False
        followed.theirs = False
        if followed.seen is not None:
            followed.handed = followed.seen.commits
        followed.offering = True
        return owed


def offered(vault_root: Path) -> None:
    """On the store thread: the due items of the last look are in the queue."""
    if (followed := _FOLLOWED.get(vault_root)) is not None:
        followed.offering = False


def unoffered(vault_root: Path, conn: Connection) -> bool:
    """Whether ``conn`` reads a foreign commit whose paths nobody handed on yet, or whose due items are not all offered.

    A point pair read there covers that commit. A due-state item that took the pair would mark the commit's own
    item as held before anyone offered it, and a process that then stopped would lose it without a trace.
    """
    followed = _FOLLOWED.get(Path(vault_root).resolve())
    if followed is None:
        return False
    try:
        return followed.owes or followed.offering or core_witness.counts(conn)[0] > followed.handed
    except core_witness.WitnessUnreadable:
        return True


def _follow(root: Path, conn: Connection, revision: int, followed: _Followed, *, marked: bool) -> None:
    """Move the caches by the audit log. An unmarked commit found them dropped, and only its paths are taken."""
    from .. import find
    from ..governance import artifact_census
    from . import rederive

    try:
        after = read.vault_triple(conn, revision)
        # What an unmarked commit changed may not be in the log, so the resolvers are left for their next reader.
        stands = {resident_catalogue.stands_at(root), find.recall_resolver_stands_at(root)} - {None, after} if marked else set()
        trail = _trail(conn, followed.point, min((stand[1] for stand in stands), default=revision))
    except Exception:  # noqa: BLE001 - an answer from dropped caches is slow, never wrong
        log.warning("the commits of another process to %s could not be read", root, exc_info=True)
        trail = None
    if trail is None:
        _drop(root)
        return
    # Newest first, so the first row of a path says whether the store still holds it.
    holds: dict[str, bool] = {}
    for seq, _revision, path, operation, from_path in trail:
        if seq > followed.point:
            holds.setdefault(path, operation != "delete" and (operation != "move" or from_path is not None))
    artifact_census.note_created(root, [path for path, held in holds.items() if held])
    artifact_census.note_touched(root, [path for path, held in holds.items() if not held])
    try:
        overlay = rederive.changes_overlay(root, holds)
    except Exception:  # noqa: BLE001 - bindings that cannot be read may name any of the paths
        overlay = True
    if overlay:
        vocabulary_registry.invalidate(root)
    if not any([_move_resolvers(root, conn, stand, after, trail) for stand in stands]):
        # The corpus has a point of its own in the log. It must not wait for a resolver that nobody keeps.
        find.advance_corpus(root, followed.seen.revision, revision, holds)
    followed.paths.update(dict.fromkeys(holds))
    followed.theirs |= any(seq > followed.point and made not in followed.own for seq, made, *_rest in trail)


def _follow_rows(conn: Connection, followed: _Followed) -> None:
    """Take the rows that the core saved since the last step. The audit log names pages only, so its results name them.

    They are read with the commits that the point pair covers. A pair that covers a row whose step nobody took would
    hide the row from the start check, and a process that then stopped would lose its due item without a trace.
    """
    from ..save_settle import RESULT

    mixed = conn.execute("SELECT CAST(value AS INTEGER) FROM store_meta WHERE key = ?", (core_witness.MIXED,)).fetchone()
    # Every commit of the core that saves a row is a mixed one.
    if mixed is not None and mixed[0] > followed.seen.commits:
        for (transition,) in conn.execute(
                "SELECT transition_id FROM txns WHERE txn_id > ? ORDER BY txn_id", (followed.txn,)).fetchall():
            # Both writers can leave results. This process already followed its own rows.
            result = conn.execute(
                "SELECT value FROM store_meta WHERE key > ? AND key < ? "
                "AND json_extract(value, '$.by') IS NOT 'python' "
                "AND json_extract(value, '$.terminal.leaf_result.audit_correlation') = ? ORDER BY key DESC LIMIT 1",
                (RESULT, RESULT + "~", transition)).fetchone()
            if result is None:
                continue
            saved = json.loads(result[0])
            added_fields = saved["terminal"]["leaf_result"].get("added_fields")
            for intent in saved["intents"]:
                if "row_saved" in intent:
                    followed.rows.append(SavedRow(
                        intent["row_saved"], transition, bool(added_fields or intent.get("collection_made"))))


def _governed(conn: Connection, seen: _Seen, now: _Seen) -> list[str]:
    """The page that each save of the core after ``seen`` hands to the due state as Python's own save does, if it has one.

    The audit log names every page of a commit, such as its log, and says nothing of saves: two saves of one page look like
    one there. So the core's results tell. A commit that nobody marked left none, and whoever made it counted it.
    The pages come in the order of their commits, in which Python observes them.
    """
    from ..save_settle import RESULT

    found: list[tuple[int, str]] = []
    # Every commit of the core that writes a page moves the revision, and leaves one result at the revision that it made.
    # One that writes none can stand at the revision of another commit, so its result does not end the search.
    left = now.revisions - seen.revisions if now.file == seen.file else 0
    if left > 0:
        # Tokens rise with time, so the new results are among the last.
        for (kept,) in conn.execute(
                "SELECT value FROM store_meta WHERE key > ? AND key < ? ORDER BY key DESC", (RESULT, RESULT + "~")):
            try:
                result = json.loads(kept)
                if result.get("by") == "python":
                    continue
                pages = next((intent for intent in result["intents"] if intent.get("wrote")), None)
                if pages is None or (revision := result["revision"]) <= seen.revision:
                    continue
            except (ValueError, LookupError, TypeError, AttributeError):
                continue  # a value that the core did not write may not stop every answer
            if (page := pages.get("governed")) is not None:
                found.append((revision, page))
            left -= 1
            if not left:
                break
    return [page for _revision, page in sorted(found)]


def _drop(root: Path) -> None:
    """Empty every cache that no commit's own key keeps true: nobody named what changed."""
    from ..collection_store import runtime
    from ..governance import artifact_census

    artifact_census.withdraw(root)
    vocabulary_registry.invalidate(Path(root))
    runtime.drop_kept_decisions(root)


def _trail(conn: Connection, point: int, revision: int) -> list[tuple] | None:
    """The audit rows after ``point`` or after ``revision``, whichever is earlier, newest first.

    None when the log cannot name the change: more rows than a read of changed pages takes, or a row without
    a path (a migration or a rollback rewrote the whole store).
    """
    rows: list[tuple] = []
    for row in conn.execute(
        "SELECT seq, revision, path, operation, from_path FROM store_audit ORDER BY seq DESC LIMIT ?",
        (read.AUDIT_ROWS_PER_READ + 1,),
    ):
        if row[0] <= point and row[1] <= revision:
            return rows
        if row[2] is None or len(rows) == read.AUDIT_ROWS_PER_READ:
            return None
        rows.append(row)
    return rows


def _move_resolvers(root: Path, conn: Connection, before: tuple, after: tuple, trail: list[tuple]) -> bool:
    """Patch the resolvers that stand at ``before``, and the corpus with them, with the present rows of every page that
    changed since. False when it left them.

    Each page commit leaves audit rows at its own revision. A revision without one changed rows that the log
    does not name (another process derived them), so the resolvers are left for their next reader to rebuild.
    """
    from .. import find, lexstore

    since = [row for row in trail if row[1] > before[1]]
    if {row[1] for row in since} != set(range(before[1] + 1, after[1] + 1)):
        return False
    paths = sorted({path for row in since for path in (row[2], row[4]) if path is not None and ownership.is_markdown(path)})
    entries: dict[str, str | None] = {}
    for start in range(0, len(paths), read.KEYS_PER_QUERY):
        batch = paths[start : start + read.KEYS_PER_QUERY]
        entries.update(conn.execute(
            f"SELECT path, title FROM {lexstore.lexical_source(conn, 'pages')} "
            # `+` keeps the planner on the key lookup: the vault flag would pick a scan of every page (from three paths on).
            f"WHERE +in_vault = 1 AND path IN ({', '.join('?' * len(batch))})", batch,
        ))
    deleted = [path for path in paths if path not in entries]
    resident_catalogue.patch(root, before, after, entries, deleted)
    find.on_store_commit(root, before, after, entries.items(), deleted, paths)
    return True
