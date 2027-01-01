"""Derive a store-mode page's rows from the intent that its commit queued.

A governed write commits page bytes, audit rows, projection intents and one derivation intent per path
in one short transaction under the vault mutation boundary (``write.commit``). The lexical, identity,
prior-path, page-fact, inbound and graph rows follow here, on the store thread, in transactions of
their own that never take that boundary: the store thread is the store's only writer, and it runs this
drain before it takes a request, a slice of at most ``SLICE_SECONDS`` a turn. A slice that its deadline
cut, with intents still due, yields the thread to the requests then queued
(``StoreServer._derive_owed``). A check that meets a page whose rows still wait reads that page from its
stored bytes (``underived_parsed``).

A batch takes intents in revision order, whole revisions where they fit, derives them
with the code that file mode uses, re-derives the pages whose links they move, deletes the intents
and advances the store revision. A drain with a deadline sizes each batch to the pages that fit in
the time it has left, at the cost a page took in the last batch (``_batch_limit``), and runs a
revision with more pages than that in pieces unless it keeps revisions whole (``drain``). A batch
that fails marks each of its intents, so that each is taken alone from then on.
A failed intent keeps its row and its reason code and retries alone, with a growing backoff, so it
holds back neither the other intents nor any reader; after ``ATTEMPTS`` status counts it as failed.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from sqlite3 import Connection, OperationalError
from typing import TYPE_CHECKING, TypeVar

from .. import find, foreground_priority, media_capacity, save_door, writer_lease
from ..cli_ops import OpError
from ..collection_store import connection
from ..governance import trusted_views
from . import dependency_pass, derive, mode, name_mention_pass, read, rederive, resident_catalogue

if TYPE_CHECKING:
    from ..collection_store.writer import CollectionWriter

log = logging.getLogger(__name__)

_Parsed = TypeVar("_Parsed")

#: The queue's operations, a closed set that collection schema 20 fixes: derive the rows of a path
#: from its stored page (or drop them when the store holds no page there), or refresh a file that the
#: store does not own from the file.
DERIVE, REFRESH = "derive", "refresh"
#: The reason codes of a failed intent, a closed set of this protocol: the vault had no room for the
#: rows, or the derivation raised.
NO_ROOM, FAILED = "no_room", "derivation_failed"
#: How many failed attempts make status count an intent as failed; it keeps retrying.
ATTEMPTS = 3
#: The most pages that one drain transaction derives; a drain with a deadline runs a revision with
#: more than a slice holds in pieces, unless it keeps revisions whole (``drain``).
BATCH_PAGES = 32
#: How long a drain that made way for the save core stays away from the store's write lock: the core
#: gives up after as long, and its commit needs far less.
CORE_TURN_SECONDS = 0.25
#: The seconds before the first retry; each later one waits twice as long, up to the most.
RETRY_SECONDS = 1.0
MAX_RETRY_SECONDS = 300.0

#: The most pending pages that a check which reads every one of them takes (``underived_parsed``):
#: 256 pages parse in about 0.15 s, at the 0.6 ms a page measured on the store thread, so a check
#: stays well inside a request's budget, and a backlog past it refuses the check until the drain
#: shrinks it.
UNDERIVED_CAP = 256
#: How long one stretch of derivation aims to hold the store thread, whether the thread derives what
#: is owed (``StoreServer._derive_owed``) or a request derives its own intents (``committed``). It
#: stays well below the mutation timeout (5 s by default), so a queued request is taken in time. It is
#: a target, not a bound: a batch transaction runs whole, so a stretch takes the batches that fit in
#: the time it has left, at the cost a page took in the last batch, and always at least one, so that
#: derivation never starves (``drain`` names the ways it overruns). A request acknowledges with its
#: derived state pending past it, and the store thread derives the rest in later stretches, between
#: its requests.
SLICE_SECONDS = 1.0
#: The longest that a read waits for the derivation of the writes acknowledged before it began
#: (``caught_up``); its request budget may cut the wait shorter.
READ_WAIT_SECONDS = 1.0
#: The share of a request's remaining budget that the wait may take, leaving the rest to the read.
READ_WAIT_BUDGET_SHARE = 0.5
#: The first and the longest pause between two looks at the queue by a waiting reader. A drain
#: wakes the reader at once; a change that signals nothing is seen only at a look.
_LOOK_FIRST_SECONDS, _LOOK_MOST_SECONDS = 0.01, 0.1

#: The vault whose derived rows this context writes without the vault mutation boundary.
_SCOPE: ContextVar[Path | None] = ContextVar("vault_store_derivation_scope", default=None)
#: The ``own_rows`` block of this context, if one is open: its commits derive their rows before their
#: request acknowledges.
_OWN_ROWS: ContextVar[_Own | None] = ContextVar("vault_store_derivation_own_rows", default=None)
#: Signalled after each drain batch commits and after each failure is recorded, so a reader waiting
#: in this process (``caught_up``) looks again at once. ``_TURNS`` counts the signals, so a reader
#: that looked just before one does not sleep through it.
_DERIVED = threading.Condition()
_TURNS = 0

#: Per vault, the commits whose resident caches still stand where the commit found them, in order:
#: ``(before, after, paths)``. The next drain moves the caches across them (``_advance``).
_UNADVANCED: dict[Path, list[tuple[tuple, tuple, tuple[str, ...]]]] = {}
_UNADVANCED_LOCK = threading.Lock()
#: Per vault, the monotonic time from which the store thread owes a drain: set by a commit, by a start
#: and by a drain that left due or retrying intents. A plain dict read, so an idle loop pays nothing.
_OWED: dict[Path, float] = {}


@contextmanager
def scope(root: Path) -> Iterator[None]:
    """Let the store's lease check accept derived-row work on ``root`` without the vault boundary.

    Only this module and the store thread's own jobs over derived rows enter it (``rederive``, ``scope_pass``,
    ``sensitivity_lineage`` and ``text_merge``), and each writes derived rows only: ``write.commit`` refuses inside it,
    so a canonical commit still needs the boundary.
    """
    token = _SCOPE.set(Path(root).resolve())
    try:
        yield
    finally:
        _SCOPE.reset(token)


def in_scope(root: Path | None = None) -> bool:
    """Whether this context derives rows, for ``root`` when one is given."""
    current = _SCOPE.get()
    return current is not None and (root is None or current == Path(root).resolve())


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(at: datetime) -> str:
    # The projection queue's whole-second UTC format, which SQLite's own clock reads.
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def enqueue(
    tx: Connection, derived: list[str], refreshed: list[str], revision: int, now: str,
    metered: frozenset[str] = frozenset(),
    moved: frozenset[str] = frozenset(),
) -> None:
    """Queue one intent per path in the commit's own transaction.

    The upsert moves the revision forward and keeps the oldest queue time; new bytes clear an earlier
    failure, so the path is derived again. ``metered`` names the paths of an original, whose derived
    rows the vault's disk floor meters when the drain writes them. Each ``derive`` intent records the
    id that its stored page claims (``claimants``), read from the bytes that this transaction holds.
    """
    claims = _claims(tx, derived)
    rows = [
        *((rel, DERIVE, int(rel in metered), int(rel in moved), claims[rel]) for rel in derived),
        *((rel, REFRESH, 0, 0, None) for rel in refreshed),
    ]
    if not rows:
        return
    tx.execute(
        "INSERT INTO store_derivation_queue(path, revision, operation, queued_at, metered, relationship_move, claim) "
        "SELECT value->>0, ?1, value->>1, ?2, value->>2, value->>3, value->>4"
        " FROM json_each(?3) WHERE 1 ORDER BY key "
        "ON CONFLICT(path) DO UPDATE SET revision = excluded.revision, operation = excluded.operation, "
        "relationship_move = MAX(relationship_move, excluded.relationship_move), "
        "metered = excluded.metered, claim = excluded.claim, attempts = 0, failed_code = NULL, retry_at = NULL",
        (revision, now, json.dumps(rows)),
    )


def _claims(conn: Connection, paths: Iterable[str]) -> dict[str, str]:
    """The id that the stored page at each of ``paths`` claims (``memory_refs.claimed_id``): '' for a
    path that holds no page or a page that claims none. Only a page that can hold an id is read."""
    from .. import memory_refs

    claims = dict.fromkeys(paths, "")
    readable = [path for path in claims if memory_refs.may_claim_id(path)]
    for path, body in _bodies(conn, readable) if readable else ():
        claims[path] = memory_refs.claimed_id(path, body)
    return claims


def fill_claims(conn: Connection) -> None:
    """Record the claim of each ``derive`` intent that holds none (NULL), from its stored page.

    The schema migration that adds claims runs it for the intents already queued, and so does a
    path that queues intents without one (``migrate``).
    """
    unknown = [path for (path,) in conn.execute(
        "SELECT path FROM store_derivation_queue WHERE operation = ? AND claim IS NULL", (DERIVE,)
    )]
    conn.executemany(
        "UPDATE store_derivation_queue SET claim = ? WHERE path = ?",
        [(claim, path) for path, claim in _claims(conn, unknown).items()],
    )


def claimants(
    conn: Connection, ids: Iterable[str] = (), *, id_range: tuple[str, str] | None = None,
) -> list[str] | None:
    """The paths of the pending ``derive`` intents whose page could hold one of ``ids``, or an id in
    ``id_range`` (from, before), in indexed reads: each intent whose recorded claim matches, and each
    whose claim is unknown (NULL).

    None when the store records no claims (its writer has not migrated it yet) or when more than
    ``UNDERIVED_CAP`` claims are unknown: the caller then reads every pending page
    (``underived_parsed`` without paths), which refuses a backlog past the cap.
    """
    try:
        unknown = conn.execute(
            "SELECT path FROM store_derivation_queue WHERE claim IS NULL AND operation = ? LIMIT ?",
            (DERIVE, UNDERIVED_CAP + 1),
        ).fetchall()
    except OperationalError:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(store_derivation_queue)")}
        if "claim" in columns:
            raise
        return None
    if len(unknown) > UNDERIVED_CAP:
        return None
    found = [path for (path,) in unknown]
    wanted = list(dict.fromkeys(ids))
    for start in range(0, len(wanted), read.KEYS_PER_QUERY):
        batch = wanted[start : start + read.KEYS_PER_QUERY]
        found.extend(path for (path,) in conn.execute(
            "SELECT path FROM store_derivation_queue WHERE operation = ? "
            f"AND claim IN ({', '.join('?' * len(batch))})",
            (DERIVE, *batch),
        ))
    if id_range is not None:
        found.extend(path for (path,) in conn.execute(
            "SELECT path FROM store_derivation_queue WHERE operation = ? AND claim >= ? AND claim < ?",
            (DERIVE, *id_range),
        ))
    return list(dict.fromkeys(found))


@dataclass(slots=True)
class _Own:
    """An ``own_rows`` block: the revision of its first commit, where its request's rows begin, and
    of its last, through which its drain keeps each revision whole."""

    revision: int | None = None
    through: int | None = None


@contextmanager
def own_rows() -> Iterator[None]:
    """Derive the rows of the commits in this block before their request acknowledges.

    For a governed trash or recovery, which settles its receipt from those rows after the release
    (``governed.settle``): its reply then reports the rows that its receipt was settled from. The
    request derives its own rows ahead of any older backlog (``drain``'s ``from_revision``): the
    store thread cannot wait for the rows that it derives itself, and a queue of older intents would
    otherwise take the whole slice and leave the receipt unsettled.
    """
    token = _OWN_ROWS.set(_Own())
    try:
        yield
    finally:
        _OWN_ROWS.reset(token)


def committed(writer: CollectionWriter, before: tuple, after: tuple, paths: tuple[str, ...]) -> None:
    """Follow a canonical commit: keep its caches current and derive its intents after the boundary.

    The resident catalogue moves to the commit's triple at once, since the commit wrote no catalogue
    row. A request on the store thread acknowledges at the commit: the thread derives the intents,
    and moves the resolver and corpus contexts, before it takes a request unless its last slice was
    cut (``StoreServer._derive_owed``), and a reader waits for them (``caught_up``). Any other
    request derives them once it has released the vault mutation boundary and before it
    acknowledges, for one slice (``SLICE_SECONDS``); so does an upload, whose rows draw on the room
    that its session reserved. A governed transition (``own_rows``) derives its own rows the same
    way, on the store thread, and an upload derives its own too: both ahead of the older intents, and
    each keeps its own revisions whole. A caller with no boundary and no request (a test, an offline
    route) derives them here. With no store thread in this process to finish what a slice leaves, as
    on an offline route, the commit keeps whole every revision up to its own that its slice reaches.
    """
    root = Path(writer.root)
    # An upload's derived rows draw on the room that its session reserved, as its page did.
    credit = media_capacity.held_commit_credit()
    own = _OWN_ROWS.get()
    if own is None and credit is not None:
        # The reservation ends with the commit's request, so its rows derive ahead of any older
        # backlog, as a governed transition's do: they begin at this commit's revision.
        own = _Own()
    if own is not None and own.revision is None:
        own.revision = after[1]
    # With no store thread to finish what one slice leaves (an offline route), the commit keeps whole
    # every revision up to its own: otherwise the rest of its own would wait for the next start.
    own_whole = after[1] if own is None and not _store_thread_finishes(root) else None
    if own is not None:
        own.through = after[1]
    # First, so that nothing below can strand the intents: should the request end before its follow
    # runs, the store thread drains before its next work.
    owe(root)
    resident_catalogue.advance(root, before, after)
    with _UNADVANCED_LOCK:
        _UNADVANCED.setdefault(root, []).append((before, after, tuple(paths)))
    if credit is None and own is None and writer_lease.terminal_follows():
        from ..collection_store import runtime

        if runtime.on_store_thread(root):
            from ..governance import egress, policy

            if not egress.caller_restricted(root) or not policy.load(root).class_scope_ids:
                return
            # A filtered reply needs the stored classes for the bytes it just committed. Give its rows one
            # derivation slice outside the mutation boundary, before egress decides whether it may name them.
            own = _Own(after[1])

    def follow() -> list[object]:
        try:
            with media_capacity.commit_credit(credit) if credit is not None else nullcontext():
                drain(
                    root, writer, deadline=time.monotonic() + SLICE_SECONDS,
                    from_revision=0 if own is None or own.revision is None else own.revision,
                    # An upload's rows draw on its reserved room only during its request, and a
                    # governed settlement reads the exact rows of its own commits: those stay whole,
                    # and another request's revision after them runs in pieces.
                    whole_through=own_whole if own is None else own.through,
                )
        except Exception:  # noqa: BLE001 - the page is durable; the store thread drains it again
            log.warning("the intents of a commit to %s could not be derived yet", root, exc_info=True)
            owe(root, time.monotonic() + RETRY_SECONDS)
        return []

    if writer_lease.defer_until_terminal_persisted(follow):
        return
    try:
        coordinator = writer_lease.active_manager()._mutation_coordinator_for(root)
        deferred = coordinator.current_thread_holds_boundary() and coordinator.defer_optional_after_release(
            (follow.__qualname__, root), follow
        )
    except Exception:  # noqa: BLE001 - with no coordinator to defer to, the caller derives them now
        log.debug("no boundary to follow the commit to %s after", root, exc_info=True)
        deferred = False
    if not deferred:
        follow()


def _store_thread_finishes(root: Path) -> bool:
    """Whether a store thread in this process derives what a commit's slice leaves. A plain dict read."""
    from ..collection_store import runtime

    server = runtime._SERVERS.get(root.resolve())
    return server is not None and server.thread.is_alive()


def owe(root: Path, at: float | None = None) -> None:
    """Record that the store thread owes ``root`` a drain from ``at`` (monotonic; now by default)."""
    when = time.monotonic() if at is None else at
    key = Path(root)
    with _UNADVANCED_LOCK:
        _OWED[key] = min(_OWED.get(key, when), when)


def owe_after_failure(root: Path, at: float) -> None:
    """Owe the next drain of ``root`` from ``at`` and no sooner, after a drain step that raised.

    It replaces the owed time where ``owe`` keeps the earlier one: the time that the failed step was
    owed from has passed, so keeping it would retry at once, in a loop.
    """
    with _UNADVANCED_LOCK:
        _OWED[Path(root)] = at


def settled(root: Path) -> None:
    """Forget an owed drain of ``root``: a file-mode vault has no queue to drain."""
    with _UNADVANCED_LOCK:
        _OWED.pop(Path(root), None)


def owed(root: Path) -> bool:
    """Whether a drain of ``root`` is owed now."""
    with _UNADVANCED_LOCK:
        when = _OWED.get(Path(root))
    return when is not None and when <= time.monotonic()


def owed_in(root: Path) -> float | None:
    """The seconds until a drain of ``root`` is owed, or None when none is."""
    with _UNADVANCED_LOCK:
        when = _OWED.get(Path(root))
    return None if when is None else max(0.0, when - time.monotonic())


def started(root: Path, writer: CollectionWriter) -> None:
    """Make every intent and name walk due when the store thread opens the store: a start retries each failed one.

    A failed intent runs alone. A restart measures the new writer independently of the previous one.
    """
    writer.handle.derivation_page_seconds = None
    # The retry marks of the derivation queue and the name walks are the vault store's own tables.
    with writer.handle.transaction(collection_free=True) as tx:
        tx.execute("UPDATE store_derivation_queue SET retry_at = NULL WHERE retry_at IS NOT NULL")
        waiting = tx.execute("SELECT 1 FROM store_derivation_queue LIMIT 1").fetchone() is not None
        # A start retries each failed name walk too.
        waiting = name_mention_pass.make_due(tx, _stamp(_now())) or waiting
    if waiting:
        owe(root)


def _advance(root: Path, writer: CollectionWriter) -> None:
    """Move the resolver and corpus contexts across the commits since the last drain, as one step.

    The commits since the last drain are contiguous, so one advance from the first one's triple to
    the last one's, over all of their paths, holds the same maps as one per commit. A store that moved
    since (the overlay job, another drain) leaves the contexts to their next reader.
    """
    with _UNADVANCED_LOCK:
        commits = _UNADVANCED.pop(root, [])
    if not commits:
        return
    contiguous = all(earlier[1] == later[0] for earlier, later in zip(commits, commits[1:], strict=False))
    revision = writer.connection.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
    if not contiguous or revision is None or revision[0] != commits[-1][1][1]:
        return
    paths = tuple(dict.fromkeys(rel for _before, _after, named in commits for rel in named))
    _advance_caches(root, commits[0][0], commits[-1][1], paths=paths)


def _advance_caches(
    root: Path, before: tuple, after: tuple, entries: tuple = (), deleted: tuple = (),
    paths: tuple[str, ...] = (),
) -> None:
    """Move the resolver and corpus contexts across a commit (``find.on_store_commit``)."""
    began = time.monotonic()
    find.on_store_commit(root, before, after, entries, deleted, paths)
    _note_long(
        "cache advance", len(paths) + len(entries) + len(deleted), "pages", time.monotonic() - began
    )


_DUE = "(retry_at IS NULL OR retry_at <= ?)"


def due(conn: Connection) -> bool:
    """Whether an intent waits to be derived now: one indexed read, cheap when the queue is empty."""
    return conn.execute(
        f"SELECT 1 FROM store_derivation_queue WHERE {_DUE} LIMIT 1", (_stamp(_now()),)
    ).fetchone() is not None


def queued(conn: Connection, besides: Iterable[str] = ()) -> bool:
    """Whether an intent other than those of ``besides`` waits in the queue, due or waiting for its retry."""
    rows = _queue_rows(
        conn, "SELECT 1 FROM store_derivation_queue WHERE path NOT IN (SELECT value FROM json_each(?)) LIMIT 1",
        (json.dumps(list(besides)),),
    )
    return bool(rows)


def queued_paths(conn: Connection, limit: int) -> list[str]:
    """At most ``limit`` paths that wait in the queue, due or waiting for their retry, in path order."""
    rows = _queue_rows(conn, "SELECT path FROM store_derivation_queue ORDER BY path LIMIT ?", (limit,))
    return [path for (path,) in rows or ()]


def pending_paths(conn: Connection, paths: list[str], *, failed_only: bool = False) -> set[str]:
    """Which of ``paths`` still have an intent, failed or not; with ``failed_only``, one whose last try failed."""
    failed = " AND failed_code IS NOT NULL" if failed_only else ""
    found: set[str] = set()
    for start in range(0, len(paths), read.KEYS_PER_QUERY):
        batch = paths[start : start + read.KEYS_PER_QUERY]
        found.update(rel for (rel,) in _queue_rows(
            conn,
            f"SELECT path FROM store_derivation_queue WHERE path IN ({', '.join('?' * len(batch))}){failed}",
            tuple(batch),
        ) or ())
    return found


def outcomes(conn: Connection, paths: list[str]) -> dict[str, tuple[str, str]]:
    """``outcome`` of each of ``paths`` on its own, in one query per key batch rather than one per path."""
    found: dict[str, tuple[int, str | None]] = {}
    for start in range(0, len(paths), read.KEYS_PER_QUERY):
        batch = paths[start : start + read.KEYS_PER_QUERY]
        found.update((path, (attempts, code)) for path, attempts, code in conn.execute(
            "SELECT path, MAX(attempts), MAX(failed_code) FROM store_derivation_queue "
            f"WHERE path IN ({', '.join('?' * len(batch))}) GROUP BY path",
            batch,
        ))
    return {path: _outcome_of(found.get(path)) for path in paths}


def _outcome_of(worst: tuple[int, str | None] | None) -> tuple[str, str]:
    if worst is None:
        return "completed", "store_derivation"
    if worst[0] >= ATTEMPTS:
        return "failed", f"store_derivation_{worst[1] or FAILED}"
    return "deferred", "store_derivation_queue"


def outcome(conn: Connection, paths: list[str]) -> tuple[str, str]:
    """The derived state of ``paths`` as an index outcome and its code, from the queue.

    ``completed`` when no intent names one of them, ``failed`` with the reason code when one reached
    ``ATTEMPTS``, else ``deferred``: the store thread still derives it.
    """
    worst: tuple[int, str | None] | None = None
    for start in range(0, len(paths), read.KEYS_PER_QUERY):
        batch = paths[start : start + read.KEYS_PER_QUERY]
        found = conn.execute(
            "SELECT MAX(attempts), MAX(failed_code) FROM store_derivation_queue "
            f"WHERE path IN ({', '.join('?' * len(batch))}) HAVING COUNT(*) > 0",
            batch,
        ).fetchone()
        if found is not None and (worst is None or found[0] > worst[0]):
            worst = found
    return _outcome_of(worst)


def _queue_rows(conn: Connection, sql: str, parameters: tuple = ()) -> list[tuple] | None:
    """The rows of ``sql`` on the queue, or None on a store that an earlier release wrote.

    That store has no queue: its release derived every page's rows in the page's own transaction, so
    nothing lags.
    """
    try:
        return conn.execute(sql, parameters).fetchall()
    except OperationalError:
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'store_derivation_queue'"
        ).fetchone() is not None:
            raise
        return None


#: The whole seconds since the oldest intent was queued, as SQLite's own clock reads them.
_OLDEST_AGE = (
    "CAST(strftime('%s', 'now') AS INTEGER) - CAST(strftime('%s', MIN(queued_at)) AS INTEGER)"
)


def lag(conn: Connection) -> tuple[int, int, int | str | None]:
    """The pending and the failed intents at ``conn``'s snapshot, and the age in seconds of the
    oldest one (None when none waits), for a reader's notice."""
    rows = _queue_rows(
        conn,
        "SELECT COUNT(*) FILTER (WHERE attempts < ?), COUNT(*) FILTER (WHERE attempts >= ?), "
        f"{_OLDEST_AGE} FROM store_derivation_queue",
        (ATTEMPTS, ATTEMPTS),
    )
    if rows is None:
        return 0, 0, None
    pending, failed, oldest = rows[0]
    return pending, failed, _age(oldest)


#: The newest intents, and whether a stored page stands at each. The revision index gives this order without a sort.
_NEWEST_INTENTS = (
    "SELECT q.path, EXISTS (SELECT 1 FROM store_pages AS p WHERE p.path = q.path) "
    "FROM store_derivation_queue AS q ORDER BY q.revision DESC, q.rowid DESC LIMIT ?"
)


def waiting_pages(conn: Connection, *, limit: int) -> list[str]:
    """The stored pages among the ``limit`` newest intents, pending or failed, the newest save first.

    The limit counts the intents that are read, so a queue full of deletions costs no more than one of pages.
    """
    return [path for path, stored in _queue_rows(conn, _NEWEST_INTENTS, (limit,)) or () if stored]


def _age(oldest: int | None) -> int | str | None:
    # A negative age is a clock that went backwards: it is not known, and it is never a zero.
    return mode.UNKNOWN if oldest is not None and oldest < 0 else oldest


def holds_back(conn: Connection, revision: int) -> bool:
    """Whether an intent at or below ``revision`` is still pending at ``conn``'s snapshot.

    One indexed read. An intent with a recorded failure holds no reader back: its retry is a second
    or more away, and status and the notice report it.
    """
    rows = _queue_rows(
        conn,
        "SELECT 1 FROM store_derivation_queue WHERE revision <= ? AND failed_code IS NULL LIMIT 1",
        (revision,),
    )
    return bool(rows)


def holds_back_file(
    conn: Connection, revision: int, file_name: str, seen: Callable[[str], bool] | None = None,
) -> bool:
    """Whether an intent at or below ``revision`` for a page named ``file_name`` is still pending, failed or not.

    ``seen``, when given, leaves out each page that it refuses.

    A failed one counts: its page's rows are as missing as a waiting one's. The queue is scanned, which a reader
    pays only after it stopped waiting for derivation (``read.request_held_back_file``); a request that waited for
    nothing never runs it, so a failed derivation alone leaves the listing ``ready`` until its retry folds the page.
    """
    suffix = "/" + file_name
    rows = _queue_rows(
        conn,
        "SELECT path FROM store_derivation_queue WHERE revision <= ? AND (path = ? OR substr(path, -?) = ?)",
        (revision, file_name, len(suffix), suffix),
    )
    return any(seen is None or seen(path) for (path,) in rows or ())


def caught_up(
    still_held_back: Callable[[], bool], seconds: float, *, may_progress: Callable[[], bool], root: Path,
) -> bool:
    """Wait while ``may_progress()`` allows and for at most ``seconds``. Return whether the rows caught up.

    The caller holds no store connection while it waits, and ``still_held_back`` opens one only for
    its look. Each drain batch and each recorded failure wakes the wait at once (``_signal``); a
    change that signals nothing, such as a later save that moves a page's intent past the reader's
    revision, is seen at the next look, after a pause that doubles up to ``_LOOK_MOST_SECONDS``. The
    waiting request lets the store thread of ``root`` run meanwhile, which a foreground request otherwise parks.
    """
    deadline = time.monotonic() + seconds
    pause = _LOOK_FIRST_SECONDS
    with foreground_priority.awaiting_bulk(owner=foreground_priority.store_thread_owner(root)):
        while True:
            with _DERIVED:
                turn = _TURNS
            if not still_held_back():
                return True
            left = deadline - time.monotonic()
            if left <= 0 or not may_progress():
                return False
            with _DERIVED:
                if _TURNS == turn:
                    _DERIVED.wait(min(pause, left))
            pause = min(pause * 2, _LOOK_MOST_SECONDS)


def over_cap(conn: Connection, *, include_failed: bool = False) -> bool:
    """Lineage bounds every parsed page. Ordinary link checks must still let an owner repair failed pages."""
    remaining = "" if include_failed else " AND attempts < ?"
    waiting = _queue_rows(
        conn,
        f"SELECT path FROM store_derivation_queue WHERE operation = ?{remaining} LIMIT ?",
        (DERIVE, UNDERIVED_CAP + 1) if include_failed else (DERIVE, ATTEMPTS, UNDERIVED_CAP + 1),
    )
    return waiting is not None and len(waiting) > UNDERIVED_CAP


def _pending_paths(conn: Connection, paths: Iterable[str] | None, *, failed_only: bool) -> dict[str, int]:
    """The ``derive`` intents that ``underived_parsed`` reads, each path with its ``attempts``, or
    the refusal that it makes."""
    wanted = None if paths is None else list(dict.fromkeys(paths))
    failed = " AND failed_code IS NOT NULL" if failed_only else ""
    if wanted is None or len(wanted) > UNDERIVED_CAP:
        if not failed_only and over_cap(conn):
            raise read.backlog_too_large()
        rows = _queue_rows(
            conn, f"SELECT path, attempts FROM store_derivation_queue WHERE operation = ?{failed}", (DERIVE,)
        )
        pending = dict(rows or ())
        if wanted is not None:
            keep = set(wanted)
            pending = {path: attempts for path, attempts in pending.items() if path in keep}
        return pending
    pending = {}
    for start in range(0, len(wanted), read.KEYS_PER_QUERY):
        batch = wanted[start : start + read.KEYS_PER_QUERY]
        rows = _queue_rows(
            conn,
            f"SELECT path, attempts FROM store_derivation_queue WHERE operation = ?{failed} "
            f"AND path IN ({', '.join('?' * len(batch))})",
            (DERIVE, *batch),
        )
        pending.update(rows or ())
    return pending


def _bodies(conn: Connection, paths: list[str]) -> Iterator[tuple[str, bytes]]:
    """The stored bytes of each of ``paths`` that the store holds a page at, in keyed reads."""
    pages = trusted_views.source(conn, "store_pages")
    for start in range(0, len(paths), read.KEYS_PER_QUERY):
        batch = paths[start : start + read.KEYS_PER_QUERY]
        yield from ((path, bytes(body)) for path, body in conn.execute(
            f"SELECT path, body FROM {pages} WHERE path IN ({', '.join('?' * len(batch))})", batch,
        ))


#: The parse of each failed page that a check reads (``underived_parsed``), by the check's kind and
#: the page's path: the ``sha256`` of the bytes that were parsed, and the result. A failed page
#: stays queued for as long as it fails, and every such check would parse it again, so a result is
#: kept while the page's bytes stay the same. A page that has not failed drains within moments, so
#: its parse is kept only for a check that asks for it (``keep``), and only while the page waits: the
#: memory never follows a backlog that a reader that never drains would hold. Process memory is right
#: for it: a result is a pure function of the path and the bytes, and a lost entry costs one parse.
_PARSED: dict[str, dict[str, tuple[str, object]]] = {}
_PARSED_LOCK = threading.Lock()
#: The most results kept per kind. A failed page is rare and its result small, so this holds a
#: failed set far past any that a vault has met; a set past it reparses each check, as before the
#: cache.
PARSED_CAP = 2048


def underived_parsed(
    conn: Connection,
    paths: Iterable[str] | None,
    kind: str,
    parse: Callable[[str, bytes], _Parsed],
    *,
    failed_only: bool = False,
    keep: bool = False,
) -> dict[str, _Parsed | None]:
    """The pages whose derived rows trail their stored bytes at ``conn``'s snapshot, each with what
    ``parse(path, bytes)`` makes of its stored bytes.

    Each ``derive`` intent, pending or failed, maps its path to the page that the store holds there,
    or to None when it holds none (a delete, or the source of a move). A check that reads link or
    identity rows derives these pages' rows from their bytes in their place, by the rule that the
    drain applies, so a derivation that failed or waits for room never lets a write trust rows that
    its page no longer gives. A ``refresh`` intent stays out: it names a file that the store does not
    own, whose rows trail the file until its drain succeeds, as an outside edit's rows trail it until
    a commit sees the edit.

    With ``paths``, only those pages count, each in a keyed read: the cost follows the caller's own
    paths, whatever the backlog. A check that asks about those pages alone, or that asks whether the
    rows it found belong to a pending page, takes this form, as does a check by id, which reads the
    pages that claim it (``claimants``). Without ``paths``, every page counts, for a check that any
    pending page could change (a new link, an id in a store whose claims are not known): its cost follows the
    backlog, so more than ``UNDERIVED_CAP`` pending pages refuse it with ``read.backlog_too_large()``
    before it reads one. The store thread derives the backlog between requests, so the retry finds it
    smaller. Only an intent that still has attempts left counts toward the cap: one that used up its
    ``ATTEMPTS`` keeps retrying on a growing backoff and never leaves the queue while it fails, so it
    would refuse every such check for good. Its bytes are read all the same, and status reports it as failed. An
    intent that failed fewer times is a backlog still, because a retry that lands removes it.

    Keyed paths that outnumber ``UNDERIVED_CAP`` could name every waiting page, so that call takes
    this form too.

    With ``failed_only``, a governed reader gets only the pages that encountered a failure.
    The reader must discard unreconciled derived rows itself. Waiting pages do not count toward
    the cap because that reader neither parses them nor returns their rows.

    ``kind`` names what ``parse`` makes, one name per parse. A page that failed (its intent has
    attempts) stays here for as long as it fails, so it is parsed once while its bytes stay the
    same, whatever the number of checks that read it: the result is kept by the page's ``sha256``,
    so a page that changed is parsed anew, and it is dropped when the intent leaves the queue
    (``_forget``). The metadata index supplies the hash without fetching the body. A page that
    has not failed is parsed on every check, as it drains soon. ``keep`` keeps its parse as well, for
    a check that every request repeats while a backlog drains; a check of every page then drops what
    waits no longer.
    """
    pending = _pending_paths(conn, paths, failed_only=failed_only)
    found: dict[str, _Parsed | None] = dict.fromkeys(pending)
    kept_paths = [path for path, attempts in pending.items() if keep or attempts]
    hashes: dict[str, str] = {}
    metadata = trusted_views.source(conn, "store_pages_meta")
    for start in range(0, len(kept_paths), read.KEYS_PER_QUERY):
        batch = kept_paths[start : start + read.KEYS_PER_QUERY]
        marks = ", ".join("?" * len(batch))
        hashes.update(
            conn.execute(f"SELECT path, sha256 FROM {metadata} WHERE path IN ({marks})", batch)
        )
    to_parse = [path for path, attempts in pending.items() if not (keep or attempts)]
    with _PARSED_LOCK:
        kept = _PARSED.get(kind, {})
        if keep and paths is None:
            for path in kept.keys() - pending.keys():
                del kept[path]
        for path, digest in hashes.items():
            held = kept.get(path)
            if held is not None and held[0] == digest:
                found[path] = held[1]  # type: ignore[assignment]  # this kind's own parse made it
            else:
                to_parse.append(path)
    for path, body in _bodies(conn, to_parse):
        found[path] = parsed = parse(path, body)
        if path in hashes:
            with _PARSED_LOCK:
                results = _PARSED.setdefault(kind, {})
                results.pop(path, None)  # a re-parsed page goes last, so the oldest goes first
                results[path] = (hashes[path], parsed)
                if len(results) > PARSED_CAP:
                    del results[next(iter(results))]
    return found


def _forget(paths: list[str]) -> None:
    """Drop the parsed results of ``paths``, whose intents left the queue."""
    with _PARSED_LOCK:
        for results in _PARSED.values():
            for path in paths:
                results.pop(path, None)


def figures(conn: Connection) -> dict:
    """The derived state for status: counts and the oldest age, never a path."""
    pending, failed, oldest = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE attempts < ?), COUNT(*) FILTER (WHERE attempts >= ?), "
        f"{_OLDEST_AGE} FROM store_derivation_queue",
        (ATTEMPTS, ATTEMPTS),
    ).fetchone()
    by_code = dict(conn.execute(
        "SELECT failed_code, COUNT(*) FROM store_derivation_queue WHERE attempts >= ? GROUP BY failed_code",
        (ATTEMPTS,),
    ).fetchall())
    state = "failed" if failed else "behind" if pending else "current"
    # The changed Entity names whose pages the store thread still revisits, after every intent.
    walks = name_mention_pass.figures(conn, ATTEMPTS)
    return {
        "derived": state,
        "derived_pending": pending,
        "derived_failed": failed,
        "derived_failed_by_code": by_code,
        "oldest_derivation_age_seconds": _age(oldest),
        "name_changes_pending": mode.UNKNOWN if walks is None else walks[0],
        "name_changes_failed": mode.UNKNOWN if walks is None else walks[1],
    }


class TurnWanted(BaseException):
    """The save core waits for the write lock that this derivation holds, so its transaction rolls back.

    It is no failure of a page: every intent stays due and counts no attempt. It is a BaseException, as
    `mutation_lock.WaitEnded` is, so that no handler of a failed step takes it for one.
    """


@dataclass(slots=True)
class Drained:
    """What one drain call did: the batches it committed, the intents that reached ``ATTEMPTS`` in it,
    whether it stopped with intents still due (a refusal, or a failure it could not record), and
    whether its deadline ended it while intents were still due (``cut``). ``catalogue_seconds`` is the
    time its batches spent folding skill pages into the context catalogue. ``collections`` says that it
    derived a collection's declaration, which a save of rows does not write in store mode."""

    batches: int = 0
    failed: int = 0
    stopped: bool = False
    cut: bool = False
    dependency_batches: int = 0
    name_lookup_work: bool = False
    catalogue_seconds: float = 0.0
    collections: bool = False


def drain(
    root: Path, writer: CollectionWriter, *, deadline: float | None = None, from_revision: int = 0,
    walk_names: bool = True, whole_through: int | None = None, stopping: bool = False,
) -> Drained:
    """Derive every due intent, a batch per transaction, until none is due or ``deadline`` passes.

    ``from_revision`` leaves the intents of older revisions to the store thread: a request derives
    only the intents that it queued itself (``own_rows``). ``walk_names`` False stops once no intent
    is due and leaves the Entity name walks to the store thread, as a request does.

    With a deadline, each batch takes only the pages that fit in the time left, at the cost that a
    page took in the last batch (``_batch_limit``), and the drain yields once not one more fits. It
    runs a revision with more pages than a whole slice holds in pieces, so that a large save holds
    neither a queued request nor a stop past its deadline. A smaller revision that does not fit the
    time left waits for the next stretch, which takes it whole. A move can include a log update
    and link rewrites, so its two ends can derive separately when the revision exceeds a slice.
    The drain keeps whole each revision up to ``whole_through``: a
    request's own commits where an upload's rows draw on its reserved room only during its request
    or a governed transition's settlement reads their exact rows, and every revision up to a commit's
    own when no store thread would finish the rest. A later revision still runs in pieces. A drain
    without a deadline yields to nothing, so it keeps every revision whole. Its first batch takes at
    least one page or one name step so a busy store makes progress. A stop checks the deadline
    after selection even for that first step. It can leave the pending work to the next start.

    The deadline is a target. A drain overruns it by the first page whatever that page costs, by a
    batch whose pages cost more than the last batch's average, by a one-intent batch that resumes a
    dependency pass over up to ``BATCH_PAGES`` linking pages, by
    a revision that it keeps whole, and by a first batch whose revision fits a slice but not the time
    left. ``_note_long`` logs each step that outlasts a slice.

    A store-thread turn also makes way for the save core (`TurnWanted`): it rolls back between two pages,
    or starts no batch, and is owed again once the core had its turn. Waiting instead, as it does for a
    request of this process, would hold the write lock that the core waits for.

    A refusal to start a transaction (lease lost, store handed off) stops the drain and leaves every
    intent as it was. A batch that raises is rolled back and each of its intents is marked
    (``_record_failure``), so that none is taken in a batch again; its paths then run one by one, so
    a single bad page only delays itself. Retry while a page fits. The next drain takes the rest alone.
    """
    root = Path(root)
    result = Drained()
    yielded = taken = made_way = False
    started = time.monotonic()
    kept = math.inf if deadline is None else -math.inf if whole_through is None else whole_through
    with _UNADVANCED_LOCK:
        _OWED.pop(root, None)
    # A store-thread turn (a deadline, not a stop) waits for a request in flight between two pages of a batch,
    # one budget for the whole turn. Only a thread inside `foreground()`, as a request's own drain is, never waits;
    # a write from `background_job()` gives way too.
    waits = foreground_priority.PassBudget() if deadline is not None and not stopping else None
    with scope(root):
        _advance(root, writer)
        while not result.stopped and (deadline is None or time.monotonic() < deadline):
            limit = _batch_limit(writer, deadline)
            if not limit:
                if taken:
                    # Not one more page fits in what is left of the slice: yield before starting it.
                    yielded = True
                    break
                # A turn that would yield before its first page would let a slow page starve.
                limit = 1
            try:
                if waits is not None:
                    _make_way(root)
                began = time.monotonic()
                batch = _next_batch(writer, from_revision, limit, whole_through=kept, wait=taken)
                if batch is None:
                    # The next revision fits a slice but not what is left of this one.
                    yielded = True
                    break
                # Even a slow selection must leave one page or name step able to advance on an ordinary turn.
                cutoff = deadline if taken or stopping else None
                if cutoff is not None and time.monotonic() >= cutoff:
                    yielded = True
                    break
                if not batch:
                    # A request derives only its own intents; the store thread walks the names.
                    if from_revision or not walk_names or not _walk_name_mentions(root, writer, result, cutoff, waits):
                        break
                    if deadline is not None:
                        # One bounded step per stretch: a queued request or a new intent goes first.
                        yielded = True
                        break
                    continue
                completed = _derive_measured(root, writer, batch, result, began, deadline, waits)
                taken = True
                if deadline is not None and result.name_lookup_work:
                    # The next name batch may have more expensive pages than this one.
                    # Yield at a committed cursor before starting another on the store thread.
                    yielded = True
                    break
                if completed or len(batch) == 1:
                    continue
                for intent in batch:
                    if result.stopped or not _batch_limit(writer, deadline):
                        break
                    _derive_measured(root, writer, [intent], result, time.monotonic(), deadline, waits)
            except connection.CollectionStoreError:
                result.stopped = True
            except TurnWanted:
                made_way = True
                break
    if made_way:
        owe(root, time.monotonic() + CORE_TURN_SECONDS)
        due_now = False
    else:
        due_now = _owe_remaining(root, writer, stopped=result.stopped)
    result.cut = due_now and deadline is not None and (yielded or time.monotonic() >= deadline)
    if result.batches or result.catalogue_seconds:  # A turn that found nothing to do says nothing.
        log.info("a derivation drain of %d batches took %.2f s, %.2f s of it in the catalogue fold",
                 result.batches, time.monotonic() - started, result.catalogue_seconds)
    if result.batches:
        from .. import working_set_runtime

        # Each committed batch moved the store revision that recall keys on.
        working_set_runtime.schedule_after_write(root, soon=result.collections)
    return result


def _batch_limit(writer: CollectionWriter, deadline: float | None) -> int:
    """The most intents that the next batch of a drain takes; 0 when not one page fits before ``deadline``.

    A fresh handle, including the stop writer, first measures a page. An indivisible revision
    takes precedence over that estimate in ``_next_batch``.
    """
    if deadline is None:
        return BATCH_PAGES
    left = deadline - time.monotonic()
    if left <= 0:
        return 0
    return _estimated_pages(writer, left)


def _estimated_pages(writer: CollectionWriter, seconds: float) -> int:
    page = writer.handle.derivation_page_seconds
    if page is None:
        return 1
    return min(BATCH_PAGES, int(seconds / page)) if page else BATCH_PAGES


def _derive_measured(
    root: Path,
    writer: CollectionWriter,
    batch: list[_Intent],
    result: Drained,
    began: float,
    deadline: float | None,
    waits: foreground_priority.PassBudget | None = None,
) -> bool:
    """``_derive``, measured from ``began``, less its catalogue fold, whose cost tracks the vault's size and not
    the batch's pages, and less the time it waited for a request (``waits``): a page costs what it takes to derive."""
    folding = result.catalogue_seconds
    waited = 0.0 if waits is None else waits.waited
    completed = _derive(root, writer, batch, result, waits)
    if waits is not None:
        waited = waits.waited - waited
    _measured(writer, len(batch), time.monotonic() - began - (result.catalogue_seconds - folding) - waited, deadline)
    return completed


def _measured(writer: CollectionWriter, pages: int, seconds: float, deadline: float | None) -> None:
    """Size the next batch from selection and derivation time per page in this one."""
    if deadline is not None:
        writer.handle.derivation_page_seconds = seconds / max(pages, 1)
    _note_long("batch", pages, "pages", seconds)


def _note_long(step: str, count: int, unit: str, seconds: float) -> None:
    """Log a derivation step that held the store thread past a slice, so its log names the step."""
    if seconds > SLICE_SECONDS:
        log.info("a derivation %s of %d %s took %.2f s, past the %.2f s slice", step, count, unit, seconds, SLICE_SECONDS)


def _owe_remaining(root: Path, writer: CollectionWriter, *, stopped: bool) -> bool:
    """Owe the next drain: now when an intent or a name walk is due, else when the first retry falls
    due. Whether one is due now.

    A drain that a refusal stopped (a handoff, a lost lease) is owed after ``RETRY_SECONDS``, so the
    store thread does not spin on the refusal.
    """
    if stopped:
        owe(root, time.monotonic() + RETRY_SECONDS)
        return False
    try:
        due_now, first_retry = writer.connection.execute(
            f"SELECT EXISTS(SELECT 1 FROM store_derivation_queue WHERE {_DUE}), "
            "MIN(retry_at) FROM store_derivation_queue",
            (_stamp(_now()),),
        ).fetchone()
        walk_due, walk_retry = name_mention_pass.schedule(writer.connection, _stamp(_now()))
    except Exception:  # noqa: BLE001 - a store that cannot be read is retried from its next start
        log.debug("the derivation queue could not be read after a drain", exc_info=True)
        return False
    due_now = due_now or walk_due
    first_retry = min((when for when in (first_retry, walk_retry) if when is not None), default=None)
    if due_now:
        owe(root)
    elif first_retry is not None:
        wait = datetime.strptime(first_retry, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) - _now()
        owe(root, time.monotonic() + max(0.0, wait.total_seconds()))
    return bool(due_now)


@dataclass(frozen=True, slots=True)
class _Intent:
    path: str
    revision: int
    operation: str
    attempts: int
    metered: int
    failed_code: str | None
    relationship_move: int
    # Carry the selected cursor so no second lookup can consume the time left before the transaction.
    cursor: dependency_pass.DependencyPass | None = None


#: The queue columns of an ``_Intent``, in the order of its fields.
_INTENT_COLUMNS = "path, revision, operation, attempts, metered, failed_code, relationship_move"


def _next_batch(
    writer: CollectionWriter, from_revision: int, limit: int, *, whole_through: float, wait: bool,
) -> list[_Intent] | None:
    """The next due intents at ``from_revision`` or later: one that failed before runs alone, so that
    it never splits a batch of new intents; new ones run in whole revisions of up to ``limit`` pages.
    A revision with more runs whole up to ``whole_through``. After it, a revision with more than a
    slice holds runs in pieces of ``limit``, and a smaller one runs whole, or returns None when
    ``wait``, for the next stretch to take whole."""
    # The revision index already orders ties by rowid. Sorting by path re-reads a bulk save on every slice.
    first = writer.connection.execute(
        f"SELECT {_INTENT_COLUMNS} FROM store_derivation_queue WHERE {_DUE} "
        "AND revision >= ? ORDER BY revision, rowid LIMIT 1",
        (_stamp(_now()), from_revision),
    ).fetchone()
    if first is None:
        return []
    cursor = dependency_pass.for_intents(writer.connection, [(first[0], first[1])]).get(first[0])
    if first[3] > 0 or cursor is not None:
        return [_Intent(*first, cursor=cursor)]
    rows = writer.connection.execute(
        f"SELECT {_INTENT_COLUMNS} FROM store_derivation_queue WHERE {_DUE} "
        "AND revision >= ? AND attempts = 0 ORDER BY revision, rowid LIMIT ?",
        (_stamp(_now()), from_revision, limit + 1),
    ).fetchall()
    intents = [_Intent(*row) for row in rows]
    if len(intents) > limit:
        last = intents[limit].revision
        intents = [intent for intent in intents[:limit] if intent.revision != last]
        fits = not intents and last > whole_through and _revision_fits_a_slice(writer, last)
        if fits and wait:
            # A fresh stretch can take the whole save without splitting a source from its destination.
            return None
        if not intents and (last <= whole_through or fits):
            rows = writer.connection.execute(
                f"SELECT {_INTENT_COLUMNS} FROM store_derivation_queue WHERE {_DUE} "
                "AND attempts = 0 AND revision = ? ORDER BY rowid",
                (_stamp(_now()), last),
            ).fetchall()
            intents = [_Intent(*row) for row in rows]
        elif not intents:
            # In pieces under a deadline: a revision run whole whatever its size held the store thread,
            # or a stop, for as long as all of its pages took, past every queued request's deadline.
            intents = [_Intent(*row) for row in rows[:limit]]
    cursors = dependency_pass.for_intents(writer.connection, [(it.path, it.revision) for it in intents])
    if cursors:
        first_cursor = min(cursor.revision for cursor in cursors.values())
        ready = [intent for intent in intents if intent.revision < first_cursor]
        if ready:
            return ready
        # A failed page can retry alongside a cursor from the same original revision.
        intent = next(intent for intent in intents if intent.path in cursors)
        return [replace(intent, cursor=cursors[intent.path])]
    return intents


def _revision_fits_a_slice(writer: CollectionWriter, revision: int) -> bool:
    """Whether the due intents of ``revision`` fit in one whole slice, at the cost that a page took in
    the last batch. A revision of just two paths stays whole even on a cold writer."""
    # A two-path save is indivisible even when a previous, unrelated page consumed the whole slice.
    pages = max(2, _estimated_pages(writer, SLICE_SECONDS))
    (count,) = writer.connection.execute(
        f"SELECT COUNT(*) FROM (SELECT 1 FROM store_derivation_queue WHERE {_DUE} "
        "AND attempts = 0 AND revision = ? LIMIT ?)",
        (_stamp(_now()), revision, pages + 1),
    ).fetchone()
    return count <= pages


def _derive(
    root: Path, writer: CollectionWriter, batch: list[_Intent], result: Drained,
    waits: foreground_priority.PassBudget | None = None,
) -> bool:
    """Derive ``batch`` in one transaction; on failure record it against each intent and return False.

    With ``waits``, the derivation makes way for the save core and waits for a request in flight between
    two of its pages, transaction open. A batch with a metered intent never waits: its room reservation
    holds the allocation lock that an upload waits on, and a wait there would stall the upload behind the
    recall it gave way to.
    """
    from . import relationships, write

    metered = {intent.path for intent in batch if intent.metered}
    give_way = None if waits is None else _give_way(root, None if metered else waits)
    if len(batch) == 1 and batch[0].cursor is not None:
        return _derive_dependency_pass(root, writer, batch[0], batch[0].cursor, result, give_way)
    started = False
    try:
        # Close the transaction before releasing capacity, including on rollback, as a commit does. A
        # derivation writes the vault store's derived rows alone, never a collection's.
        with ExitStack() as allocations, writer.handle.transaction(collection_free=True) as tx:
            started = True
            row = tx.execute("SELECT mode, revision FROM store_mode WHERE id = 1").fetchone()
            if row is None or row[0] != mode.STORE_MODE:
                # A rollback empties the queue; until it commits, nothing here is derived.
                result.stopped = True
                return True
            rederive.adopt_change_journal(tx)
            stored = _stored(tx, [intent.path for intent in batch if intent.operation == DERIVE])
            written = [intent.path for intent in batch if intent.path in stored]
            removed = [intent.path for intent in batch
                       if intent.operation == DERIVE and intent.path not in stored]
            refreshed = [intent.path for intent in batch if intent.operation == REFRESH]
            before = read.vault_triple(tx, row[1])
            relationship_moves = tuple(intent.path for intent in batch if intent.relationship_move)
            prepared, reserve_graph, settle = allocations.enter_context(write.derived_room(
                writer, tx, [rel for rel in written if rel in metered],
                tuple(rel for rel in removed if rel in metered),
            ))
            delta = derive.derive_paths(
                tx, root, written=written, removed=removed, refreshed=refreshed,
                before=before, prepared_lexical=prepared, reserve_graph=reserve_graph,
                metered=frozenset(metered), relationship_moves=frozenset(relationship_moves),
                dependency_revisions={intent.path: intent.revision for intent in batch},
                dependency_limit=BATCH_PAGES,
                give_way=give_way,
                # An intent that failed before runs alone; its walks step on the store thread instead.
                name_walk_step=not any(intent.attempts for intent in batch),
            )
            settle()
            completed = [intent.path for intent in batch if intent.path not in delta.pending_dependencies]
            fold_skills(root, (*written, *removed, *refreshed), result)
            dependency_pass.discard(tx, completed)
            tx.executemany(
                "DELETE FROM store_derivation_queue WHERE path = ?", [(path,) for path in completed]
            )
            revision = row[1] + 1
            if relationship_moves:
                relationships.reproject_moved(tx, relationship_moves, revision=revision, at=write.timestamp())
            tx.execute("UPDATE store_mode SET revision = ? WHERE id = 1", (revision,))
            after = read.vault_triple(tx, revision)
    except Exception as error:  # noqa: BLE001 - a failed intent is recorded and retried, never lost
        if not started:
            raise  # a refusal before the transaction (lease, handoff) is no attempt: the drain stops
        _record_failure(writer, batch, error, result)
        return False
    result.batches += 1
    result.name_lookup_work |= delta.name_lookup_work
    _forget([intent.path for intent in batch])
    # After the transaction: a reader that meets the advanced catalogue must see this revision.
    resident_catalogue.remember(root, after, delta.catalogue)
    _advance_caches(root, before, after, delta.entries, delta.deleted)
    _signal()
    from .. import working_set_runtime

    # A declaration is a file of its collection and no stored page, so its intent refreshes it.
    result.collections |= working_set_runtime.names_collection(intent.path for intent in batch)
    return True


def _make_way(root: Path) -> None:
    if save_door.turn_wanted(root):
        raise TurnWanted()


def _give_way(root: Path, waits: foreground_priority.PassBudget | None) -> Callable[[], None]:
    """What a store-thread turn does between two pages: make way for the save core, then, with ``waits``,
    wait for a request in flight.

    The turn is a pass of the store thread, so a request that waits on that thread releases it alone.
    """
    if waits is None:
        return partial(_make_way, root)
    wait = partial(foreground_priority.give_way, waits, owner=foreground_priority.store_thread_owner(root))

    def between_pages() -> None:
        if not save_door.serving(root):
            wait()
            return
        _make_way(root)
        # A request that needs the core would otherwise wait for this wait to end.
        wait(until=partial(save_door.turn_wanted, root))
        _make_way(root)

    return between_pages


def fold_skills(root: Path, paths: Iterable[str], result: Drained | None = None) -> None:
    """Fold a batch's skill pages into the context catalogue, before the batch of ``result`` commits.

    A recall answers from the catalogue and only schedules its whole fold, so a skill would otherwise
    reach the recall after next. A failed fold raises: the batch fails, and the queue retries it. The save
    core derives its own pages, so their skills fold with no batch.
    """
    from .. import context_catalogue, vault_skills

    skills = [rel for rel in paths if vault_skills.is_skill_file(rel)]
    if not skills:
        return
    began = time.monotonic()
    try:
        context_catalogue.fold_paths(root, skills)
    finally:
        seconds = time.monotonic() - began
        if result is not None:
            result.catalogue_seconds += seconds
        _note_long("catalogue fold", len(skills), "pages", seconds)


def _derive_dependency_pass(
    root: Path, writer: CollectionWriter, intent: _Intent,
    cursor: dependency_pass.DependencyPass, result: Drained, give_way: Callable[[], None] | None = None,
) -> bool:
    """Commit a cursor and its graph rows together. The page's receipt covers both phases.

    ``give_way`` runs between two pages, transaction open, as in `_derive`.
    """
    from . import write

    started = False
    try:
        with ExitStack() as allocations, writer.handle.transaction(collection_free=True) as tx:
            started = True
            mode_row = tx.execute("SELECT mode, revision FROM store_mode WHERE id = 1").fetchone()
            if mode_row is None or mode_row[0] != mode.STORE_MODE:
                result.stopped = True
                return True
            before = read.vault_triple(tx, mode_row[1])
            _, reserve_graph, settle = allocations.enter_context(write.derived_room(
                writer, tx, [], (), graph_continuation=intent.path if intent.metered else None,
            ))
            completed = derive.resume_dependencies(
                tx, root, before, cursor, limit=BATCH_PAGES, reserve_graph=reserve_graph, give_way=give_way,
            )
            settle()
            if completed:
                dependency_pass.discard(tx, [intent.path])
                tx.execute("DELETE FROM store_derivation_queue WHERE path = ?", (intent.path,))
            elif intent.failed_code is not None:
                tx.execute(
                    "UPDATE store_derivation_queue SET attempts = 0, retry_at = NULL, failed_code = NULL WHERE path = ?",
                    (intent.path,),
                )
            revision = mode_row[1] + 1
            tx.execute("UPDATE store_mode SET revision = ? WHERE id = 1", (revision,))
            after = read.vault_triple(tx, revision)
    except Exception as error:  # noqa: BLE001 - Retry the receipt that owns the interrupted cursor.
        if not started:
            raise
        _record_failure(writer, [intent], error, result)
        return False
    result.batches += 1
    resident_catalogue.advance(root, before, after)
    _advance_caches(root, before, after)
    result.dependency_batches += 1
    _signal()
    return True


def _walk_name_mentions(
    root: Path, writer: CollectionWriter, result: Drained, deadline: float | None,
    waits: foreground_priority.PassBudget | None = None,
) -> bool:
    """Run one bounded step of the due Entity name walks in one transaction; whether a step ran.

    No reader waits on a walk: its Entity's receipt completed with the walk's first step, and status
    counts the walks that remain. A step of one walk that raises counts an attempt against it, and the
    walk waits out a backoff, as a failed intent does. A step of several walks that raises counts
    none: each of its walks then steps alone, on this drain or the next, as the intents of a failed
    batch derive one by one (``name_mention_pass.isolate``).
    """
    keys = name_mention_pass.due_keys(writer.connection, _stamp(_now()))
    began = time.monotonic()
    if not keys or (deadline is not None and began >= deadline):
        return False
    try:
        # No allocation lock is held, so a store-thread turn waits for a request between two lookups.
        return _step_name_walks(root, writer, result, keys, None if waits is None else _give_way(root, waits))
    finally:
        _note_long("name walk step", len(keys), "walks", time.monotonic() - began)


def _step_name_walks(
    root: Path, writer: CollectionWriter, result: Drained, keys: list[str],
    give_way: Callable[[], None] | None = None,
) -> bool:
    """One step of the due name walks ``keys``, in one transaction (``_walk_name_mentions``)."""
    started = False
    reached: dict[str, tuple[int, str]] = {}
    try:
        with writer.handle.transaction(collection_free=True) as tx:
            started = True
            mode_row = tx.execute("SELECT mode, revision FROM store_mode WHERE id = 1").fetchone()
            if mode_row is None or mode_row[0] != mode.STORE_MODE:
                result.stopped = True
                return True
            before = read.vault_triple(tx, mode_row[1])
            derive.resume_name_mentions(tx, root, before, keys, reached, give_way=give_way)
            revision = mode_row[1] + 1
            tx.execute("UPDATE store_mode SET revision = ? WHERE id = 1", (revision,))
            after = read.vault_triple(tx, revision)
    except Exception as error:  # noqa: BLE001 - a failed walk is recorded and retried, never lost
        if not started:
            raise
        log.warning("an Entity name walk failed (%s)", type(error).__name__, exc_info=not isinstance(error, OpError))
        try:
            # The name-walk record is the vault store's own table, so the kept view decisions hold.
            with writer.handle.transaction(collection_free=True) as tx:
                if len(keys) > 1:
                    name_mention_pass.isolate(tx, keys, _stamp(_now()))
                else:
                    name_mention_pass.record_failure(tx, keys[0], _retry_at, reached)
        except Exception:  # noqa: BLE001 - the walks stay due, and the next drain counts this attempt
            log.warning("a failed name walk could not be recorded", exc_info=True)
            result.stopped = True
        return True
    result.batches += 1
    resident_catalogue.advance(root, before, after)
    _advance_caches(root, before, after)
    _signal()
    return True


def _signal() -> None:
    global _TURNS
    with _DERIVED:
        _TURNS += 1
        _DERIVED.notify_all()


def _stored(tx: Connection, paths: list[str]) -> set[str]:
    found: set[str] = set()
    for start in range(0, len(paths), read.KEYS_PER_QUERY):
        batch = paths[start : start + read.KEYS_PER_QUERY]
        found.update(rel for (rel,) in tx.execute(
            f"SELECT path FROM store_pages WHERE path IN ({', '.join('?' * len(batch))})", batch,
        ))
    return found


def _retry_at(attempts: int) -> str:
    """When work that has failed ``attempts`` times is due again: a backoff that doubles to a cap."""
    return _stamp(_now() + timedelta(seconds=min(RETRY_SECONDS * 2 ** (attempts - 1), MAX_RETRY_SECONDS)))


def _record_failure(writer: CollectionWriter, batch: list[_Intent], error: Exception, result: Drained) -> None:
    """Record a failure against each intent of a failed batch, or against the one that failed.

    A batch of several intents cannot say which of them failed: each is marked (attempts 1, no
    reason code and no retry time), and so stays due and still holds a reader back, but
    ``_next_batch`` takes an intent that has attempts alone from then on. The drain retries them while
    time remains. A later turn takes the rest the same way, so one bad page never fails the batch
    of the others again. The mark counts no attempt: a page's own failures are the ones that make it
    failed, as before a batch was marked. The mark survives a restart, as the queue does.
    """
    if len(batch) > 1:
        log.info("a derivation batch failed (%s); deriving its paths one by one", type(error).__name__)
        try:
            # The queue is the vault store's own table, so the kept view decisions hold.
            with writer.handle.transaction(collection_free=True) as tx:
                # Only the intents that failed: a newer write to a path reset its row meanwhile.
                tx.executemany(
                    "UPDATE store_derivation_queue SET attempts = 1 "
                    "WHERE path = ? AND revision = ? AND attempts = 0",
                    [(intent.path, intent.revision) for intent in batch],
                )
        except Exception:  # noqa: BLE001 - the batch then fails again, as it did before the count
            log.warning("a failed derivation batch could not be recorded", exc_info=True)
        return
    [intent] = batch
    code = NO_ROOM if isinstance(error, OpError) and error.code == media_capacity.UPLOAD_SPACE_BUSY else FAILED
    # A batch's mark (attempts 1, no code) counted nothing that left a reason, so the first failure
    # on its own is the page's first.
    attempts = intent.attempts + 1 if intent.failed_code else 1
    log.warning("a store page's derivation failed (%s, attempt %d)", type(error).__name__, attempts,
                exc_info=not isinstance(error, OpError))
    try:
        # The queue is the vault store's own table, so the kept view decisions hold.
        with writer.handle.transaction(collection_free=True) as tx:
            # Only the intent that failed: a newer write to the path reset its row meanwhile.
            tx.execute(
                "UPDATE store_derivation_queue SET attempts = ?, retry_at = ?, failed_code = ? "
                "WHERE path = ? AND revision = ?",
                (attempts, _retry_at(attempts), code, intent.path, intent.revision),
            )
    except Exception:  # noqa: BLE001 - the intent stays due, and the next drain counts this attempt
        log.warning("a failed derivation could not be recorded", exc_info=True)
        # Still due, it would be taken again at once: this drain ends, and the next one retries it.
        result.stopped = True
        return
    # A recorded failure no longer holds a reader back.
    _signal()
    if attempts == ATTEMPTS:
        result.failed += 1
