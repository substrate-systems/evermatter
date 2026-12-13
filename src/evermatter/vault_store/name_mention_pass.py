"""Durable name walks: the pages that an Entity name change re-derives, one bounded step at a time.

A walk exists for each name key whose Entity ownership or single-word spelling changed. It reads
two phases in turn: the pages whose graph rows recorded the name (their dependency rows), then the
pages whose prose may mention it now (the name candidates). A page of the first phase re-derives as
it is. A page of the second re-derives only when the exact matcher finds one of the walk's names in
its prose, so a casefolded candidate that the matcher refuses costs a read and no re-derivation.

Store mode runs the first step inside the Entity's own derivation and the rest on the store thread
once no intent is due, so the Entity's receipt never waits on the walk. File mode runs a step with
each graph drain that repairs the Entity. Both keep their walks in this table: the vault store's, or
the graph sidecar's.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from sqlite3 import Connection, OperationalError
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ..name_mentions import NameIndex

TABLE = "graph_name_mention_pass"
#: Every Entity whose change started or restarted a walk, one row each.
ENTITIES = "graph_name_mention_pass_entities"

#: The index probes, and the pages re-derived, in one step.
NAME_MENTION_BATCH = 20
#: The candidate pages whose prose one step reads. A read is one parse, far cheaper than re-deriving.
NAME_MENTION_CHECKS = 100

#: The phases of a walk: the pages that recorded the name, then the pages that may mention it now.
RECORDED, CANDIDATES = 0, 1

#: A scan position. Scan positions order as their pages do, so walks that scan can share one scan.
SCAN = "scan:"

#: A failed position that only the walk's end passes: the failed step's own end is not known, or it
#: ended the walk.
END = (CANDIDATES + 1, "")

#: The store's Entity name generation: a new value whenever a commit may change the Entity names.
ENTITY_NAMES = "vault_store_entity_names"

_WALK_COLUMNS = "name_key, phase, after, attempts, retry_at, spellings, failed_phase, failed_after"


@dataclass(frozen=True, slots=True)
class Walk:
    name_key: str
    #: Every Entity whose change started or restarted the walk. File mode keeps their receipts queued
    #: until the walk ends, and a restricted reader hears of the walk when it may see any of them.
    paths: frozenset[str]
    phase: int = RECORDED
    after: str = ""
    attempts: int = 0
    retry_at: str | None = None
    #: The spellings of the name that the changed Entities had before and have now. A page whose
    #: rows the change may move holds one of them, or a spelling that an Entity answers to now.
    spellings: frozenset[str] = frozenset()
    #: The (phase, position) where the furthest failed step would have ended, so its failing page lies
    #: at or before it. The walk keeps its failed attempts until a step that succeeds reaches that
    #: position, also after a restart sends it back, or until the walk ends.
    failed_at: tuple[int, str] | None = None


class Candidates(Protocol):
    """Where a walk finds the pages that may mention a name, and their sources."""

    def seek(self, key: str, after: str, size: int) -> list[tuple[str, str]] | None:
        """Up to ``size`` (path, position) pages after ``after`` that may hold ``key``; None with no index.

        Positions order as strings, as their pages do in the seek.
        """

    def scan(self, after: str, size: int) -> list[tuple[str, str]]:
        """Up to ``size`` (path, position) pages after ``after``, positions ordered as ``SCAN`` says."""

    def sources(self, paths: Sequence[str]) -> Mapping[str, str]:
        """The source text of each of ``paths`` that still has a page."""


def create_schema(conn: Connection) -> None:
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            name_key TEXT PRIMARY KEY, phase INTEGER NOT NULL,
            after TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, retry_at TEXT,
            spellings TEXT NOT NULL DEFAULT '[]', failed_phase INTEGER, failed_after TEXT
        )
    """)
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {ENTITIES} (
            path TEXT NOT NULL, name_key TEXT NOT NULL, PRIMARY KEY (path, name_key)
        ) WITHOUT ROWID
    """)
    conn.execute(f"CREATE INDEX IF NOT EXISTS {ENTITIES}_key ON {ENTITIES}(name_key)")


def present(conn: Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (TABLE,)).fetchone() is not None


def _walks(conn: Connection, where: str, parameters: tuple, *, limit: int = -1) -> list[Walk]:
    try:
        rows = conn.execute(
            f"SELECT {_WALK_COLUMNS}, (SELECT json_group_array(entity.path) FROM {ENTITIES} entity "
            f"WHERE entity.name_key = walk.name_key) FROM {TABLE} walk WHERE {where} ORDER BY name_key LIMIT ?",
            (*parameters, limit),
        ).fetchall()
    except OperationalError:
        if present(conn):
            raise
        return []  # The owner upgrade has not created the table yet.
    return [
        Walk(
            key, frozenset(json.loads(paths)), phase, after, attempts, retry_at, frozenset(json.loads(spellings)),
            None if failed_phase is None else (failed_phase, failed_after),
        )
        for key, phase, after, attempts, retry_at, spellings, failed_phase, failed_after, paths in rows
    ]


def for_paths(conn: Connection, paths: Sequence[str]) -> list[Walk]:
    """The walks that the changes of these Entities started or restarted."""
    if not paths:
        return []
    return _walks(
        conn, f"name_key IN (SELECT name_key FROM {ENTITIES} WHERE path IN (SELECT value FROM json_each(?)))",
        (json.dumps(list(paths)),),
    )


def for_keys(conn: Connection, keys: Sequence[str]) -> list[Walk]:
    return _walks(conn, "name_key IN (SELECT value FROM json_each(?))", (json.dumps(list(keys)),))


def due_keys(conn: Connection, now: str) -> list[str]:
    """The keys of the walks that the next step runs, among those whose retry time has come.

    A walk that waits to retry a failed step steps alone when its retry comes, as a failed intent
    derives alone, so that a page that keeps failing holds back no other walk. A step of several
    walks that fails cannot say which of them failed, so each of them retries alone at once
    (``isolate``). Otherwise the step takes up to ``NAME_MENTION_BATCH`` walks that wait for no
    retry. A step that succeeds, or a restart, ends the wait, and the walk's failed attempts and
    failure mark then speak only to status: a restarted walk keeps them until it gets past its
    failing page, and it steps beside the other walks.
    """
    due = "retry_at IS NULL OR retry_at <= ?"
    first = _walks(conn, due, (now,), limit=1)
    if not first:
        return []
    if first[0].retry_at is not None:
        return [first[0].name_key]
    return [walk.name_key for walk in _walks(conn, "retry_at IS NULL", (), limit=NAME_MENTION_BATCH)]


def schedule(conn: Connection, now: str) -> tuple[bool, str | None]:
    """Whether a walk is due now, and the earliest retry time of the others."""
    try:
        due, first = conn.execute(
            f"SELECT EXISTS(SELECT 1 FROM {TABLE} WHERE retry_at IS NULL OR retry_at <= ?), "
            f"MIN(retry_at) FROM {TABLE}",
            (now,),
        ).fetchone()
    except OperationalError:
        if present(conn):
            raise
        return False, None
    return bool(due), first


def restarted(walks: Sequence[Walk], changed: Mapping[str, Mapping[str, Collection[str]]]) -> list[Walk]:
    """``walks`` with each changed key of an Entity started again; a key that did not change keeps its progress.

    ``changed`` maps each Entity to its changed keys and their spellings (``name_mentions.changed_spellings``).
    A key started again keeps the spellings, the Entities, the failed attempts and the failed position
    of its earlier walk: pages after that walk's position may still hold those spellings, and a reader
    who may see one of those Entities still hears of the walk, and of its failure until a step gets past
    the page that failed. It runs now.
    """
    held = {walk.name_key: walk for walk in walks}
    fresh: dict[str, Walk] = {}
    for path, keys in sorted(changed.items()):
        for key, spellings in sorted(keys.items()):
            earlier = fresh.get(key) or held.get(key)
            fresh[key] = Walk(
                key, frozenset({path}) | (earlier.paths if earlier else frozenset()),
                attempts=earlier.attempts if earlier else 0,
                spellings=frozenset(spellings) | (earlier.spellings if earlier else frozenset()),
                failed_at=earlier.failed_at if earlier else None,
            )
    kept = [walk for walk in walks if walk.name_key not in fresh]
    return sorted((*kept, *fresh.values()), key=lambda walk: walk.name_key)


def changed_keys(changed: Mapping[str, Mapping[str, Collection[str]]]) -> list[str]:
    """The name keys that ``changed`` (``name_mentions.changed_spellings``) starts again."""
    return sorted({key for keys in changed.values() for key in keys})


def restart(conn: Connection, changed: Mapping[str, Mapping[str, Collection[str]]]) -> None:
    """Walk again each changed key, in the caller's transaction; every other key keeps its progress.

    The key's walk is looked up by key, whichever Entity started it, so it keeps that walk's spellings.
    """
    store(conn, restarted(for_keys(conn, changed_keys(changed)), changed), ())


def continuing(
    conn: Connection, paths: Sequence[str], changed: Mapping[str, Mapping[str, Collection[str]]],
) -> list[Walk]:
    """The walks of the Entities at ``paths`` and of each changed key, every changed key started again.

    A changed key's walk is looked up by key, whichever Entity started it, so it keeps that walk's spellings.
    """
    held = {walk.name_key: walk for walk in (*for_paths(conn, paths), *for_keys(conn, changed_keys(changed)))}
    return restarted(list(held.values()), changed)


def store(conn: Connection, remaining: Sequence[Walk], ended: Sequence[Walk]) -> None:
    """Record the walks that continue, and drop the ones that ended, in the caller's transaction."""
    conn.executemany(
        f"INSERT OR REPLACE INTO {TABLE}({_WALK_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(walk.name_key, walk.phase, walk.after, walk.attempts, walk.retry_at, json.dumps(sorted(walk.spellings)),
          *(walk.failed_at or (None, None))) for walk in remaining],
    )
    # A walk's Entities only grow while it runs, so a continuing walk adds rows and removes none.
    conn.executemany(
        f"INSERT OR IGNORE INTO {ENTITIES}(path, name_key) VALUES (?, ?)",
        [(path, walk.name_key) for walk in remaining for path in sorted(walk.paths)],
    )
    for table in (TABLE, ENTITIES):
        conn.executemany(f"DELETE FROM {table} WHERE name_key = ?", [(walk.name_key,) for walk in ended])


def isolate(conn: Connection, keys: Sequence[str], now: str) -> None:
    """Make each walk of a failed step of several walks retry alone at ``now``, counting no attempt.

    The step cannot say which walk reached the failing page, so none is charged: each walk's own
    step then fails or succeeds on its own pages (``record_failure``).
    """
    conn.execute(
        f"UPDATE {TABLE} SET retry_at = ? WHERE retry_at IS NULL AND name_key IN (SELECT value FROM json_each(?))",
        (now, json.dumps(list(keys))),
    )


def record_failure(
    conn: Connection, key: str, retry_at: Callable[[int], str], reached: Mapping[str, tuple[int, str]],
) -> None:
    """Count a failed step against the walk of ``key``, which stepped alone; ``retry_at`` gives the
    retry time of an attempt count.

    ``reached`` holds where the step would have taken the walk if it continues
    (``derive.resume_name_mentions``). The failing page lies at or before that position. A walk the
    step would have ended, or one the step failed before it knew where, is marked with ``END``. An
    earlier failure that the walk has not got past yet keeps the further mark.
    """
    for walk in for_keys(conn, [key]):
        mark = reached.get(walk.name_key, END)
        if walk.failed_at is not None:
            mark = _further(walk.failed_at, mark)
        conn.execute(
            f"UPDATE {TABLE} SET attempts = ?, retry_at = ?, failed_phase = ?, failed_after = ? WHERE name_key = ?",
            (walk.attempts + 1, retry_at(walk.attempts + 1), *mark, walk.name_key),
        )


def _passed(position: tuple[int, str], mark: tuple[int, str]) -> bool:
    """Whether a walk at ``position`` has reached ``mark``, a (phase, position) pair: every page up to it is behind.

    Positions of one order compare as strings. The candidates phase has several orders: the scan, and
    the index of each catalogue generation, whose rowids a whole rebuild renumbers. A position in one
    of them never reaches a mark in another, so such a walk keeps its failure until it ends.
    """
    (phase, after), (mark_phase, mark_after) = position, mark
    if phase != mark_phase:
        return phase > mark_phase
    if not mark_after:
        return True
    if phase == CANDIDATES and _order(after) != _order(mark_after):
        return False
    return after >= mark_after


def _order(after: str) -> str:
    """The order of a candidates position: the scan, or one index, which the rowid after the last colon seeks."""
    return SCAN if after.startswith(SCAN) else after.rpartition(":")[0]


def _further(mark: tuple[int, str], other: tuple[int, str]) -> tuple[int, str]:
    """The mark that a walk reaches last of two; ``END`` when they come from different orders."""
    if _passed(other, mark):
        return other
    return mark if _passed(mark, other) else END


def make_due(conn: Connection, now: str) -> bool:
    """Make every walk due at ``now``, as a store start does for every intent; whether any walk waits.

    A walk that waits to retry keeps a retry time, ``now``, so it still steps alone.
    """
    try:
        conn.execute(f"UPDATE {TABLE} SET retry_at = ? WHERE retry_at > ?", (now, now))
        return conn.execute(f"SELECT 1 FROM {TABLE} LIMIT 1").fetchone() is not None
    except OperationalError:
        if present(conn):
            raise
        return False


def figures(conn: Connection, attempts: int) -> tuple[int, int] | None:
    """The walks still pending and the ones that failed ``attempts`` times; None without the table."""
    if not present(conn):
        return None
    pending, failed = conn.execute(
        f"SELECT COUNT(*) FILTER (WHERE attempts < ?), COUNT(*) FILTER (WHERE attempts >= ?) FROM {TABLE}",
        (attempts, attempts),
    ).fetchone()
    return pending, failed


# ---------------------------------------------------------------------- the step


@dataclass(slots=True)
class _Budget:
    lookups: int
    pages: int
    checks: int


def advance(
    conn: Connection,
    walks: Sequence[Walk],
    *,
    names: NameIndex,
    covered: Collection[str],
    candidates: Candidates,
    lookups: int = NAME_MENTION_BATCH,
    pages: int = NAME_MENTION_BATCH,
    checks: int = NAME_MENTION_CHECKS,
) -> tuple[list[str], list[Walk], list[Walk]]:
    """One bounded step of ``walks``: the pages to re-derive, the walks that continue, the walks that ended.

    ``lookups`` bounds the index probes, ``pages`` the re-derived pages, and ``checks`` the candidate
    pages whose prose the step reads. A page in ``covered`` derives anyway and costs nothing. Each walk
    takes at most an even share of the pages and checks left for the walks still owed a turn, so a
    long walk holds back no other walk; what a walk leaves passes to the walks after it. Walks that
    use the scan share one, with what the other walks left: it visits each page once and checks it
    against every name behind it.

    The pages draw on no derived room: only an original and a move of one are metered paths, and an
    original has no Entity names, so no walk starts at a metered path.
    """
    from .. import name_mentions

    # Pages are checked against the walks' names, old and new, not only against the current index.
    probe = name_mentions.walk_index(names, {walk.name_key: walk.spellings for walk in walks})
    budget = _Budget(lookups, pages, checks)
    found: list[str] = []
    seen = set(covered)
    states = {walk.name_key: walk for walk in sorted(walks, key=lambda walk: walk.name_key)}
    ended: dict[str, Walk] = {}
    mentioned: dict[str, frozenset[str]] = {}

    def advanced(walk: Walk, **changes: object) -> None:
        moved = replace(walk, retry_at=None, **changes)
        # A step over pages before the failing one proves nothing about it, as after a restart.
        if walk.failed_at is None or _passed((moved.phase, moved.after), walk.failed_at):
            moved = replace(moved, attempts=0, failed_at=None)
        states[walk.name_key] = moved

    # Each walk is owed one turn; a walk that reaches its candidates in its turn over recorded pages
    # takes that turn there.
    owed = len(states)

    def share(left: int) -> int:
        return max(1, left // max(owed, 1))

    def mentions(path: str, texts: Mapping[str, str]) -> frozenset[str]:
        if path not in mentioned:
            text = texts.get(path)
            mentioned[path] = frozenset() if text is None else name_mentions.keys_in_prose(path, text, probe)
        return mentioned[path]

    stopped = False
    for walk in [walk for walk in states.values() if walk.phase == RECORDED]:
        if budget.lookups == 0 or budget.pages == 0:
            stopped = True
            break
        budget.lookups -= 1
        room = share(budget.pages)
        size = room + len(seen) + 1
        rows = _recorded(conn, walk.name_key, walk.after, size)
        after, complete = walk.after, True
        for path, position in rows:
            if path not in seen:
                if room == 0:
                    complete = False
                    break
                found.append(path)
                seen.add(path)
                room -= 1
                budget.pages -= 1
            after = position
        if complete and len(rows) < size:
            advanced(walk, phase=CANDIDATES, after="")
        else:
            advanced(walk, after=after)
            owed -= 1

    scanning: list[Walk] = []
    seeking = not stopped
    for walk in [walk for walk in states.values() if walk.phase == CANDIDATES]:
        if not seeking:
            if not stopped:
                scanning.append(walk)
            continue
        if budget.lookups == 0 or budget.checks == 0 or budget.pages == 0:
            stopped = True
            break
        budget.lookups -= 1
        checks, room = share(budget.checks), share(budget.pages)
        size = checks + 1
        rows = candidates.seek(walk.name_key, walk.after, size)
        if rows is None:
            # No index now: this walk and every later one share one scan.
            seeking = False
            scanning.append(walk)
            continue
        owed -= 1
        texts = candidates.sources(_unseen(rows, seen, checks))
        after, complete = walk.after, True
        for path, position in rows:
            if path not in seen:
                if checks == 0 or room == 0:
                    complete = False
                    break
                checks -= 1
                budget.checks -= 1
                if walk.name_key in mentions(path, texts):
                    found.append(path)
                    seen.add(path)
                    room -= 1
                    budget.pages -= 1
            after = position
        if complete and len(rows) < size:
            ended[walk.name_key] = states.pop(walk.name_key)
        else:
            advanced(walk, after=after)

    if scanning and not stopped and budget.lookups and budget.checks and budget.pages:
        budget.lookups -= 1
        positions = {walk.name_key: walk.after if walk.after.startswith(SCAN) else "" for walk in scanning}
        size = budget.checks + 1
        rows = candidates.scan(min(positions.values()), size)
        texts = candidates.sources(_unseen(rows, seen, budget.checks))
        complete = True
        for path, position in rows:
            behind = {key for key, at in positions.items() if at < position}
            if path not in seen and behind:
                if budget.checks == 0 or budget.pages == 0:
                    complete = False
                    break
                budget.checks -= 1
                if behind & mentions(path, texts):
                    found.append(path)
                    seen.add(path)
                    budget.pages -= 1
            positions.update(dict.fromkeys(behind, position))
        for walk in scanning:
            if complete and len(rows) < size:
                ended[walk.name_key] = states.pop(walk.name_key)
            elif positions[walk.name_key] != walk.after:
                advanced(walk, after=positions[walk.name_key])
    return found, list(states.values()), list(ended.values())


def _unseen(rows: Sequence[tuple[str, str]], seen: Collection[str], limit: int) -> list[str]:
    """The first ``limit`` paths of ``rows`` that the step would read, in one batched read."""
    paths: list[str] = []
    for path, _position in rows:
        if path not in seen and path not in paths:
            if len(paths) == limit:
                break
            paths.append(path)
    return paths


def _recorded(conn: Connection, key: str, after: str, size: int) -> list[tuple[str, str]]:
    from ..epistemic_graph import name_mention_dependency_key

    return [(path, path) for (path,) in conn.execute(
        "SELECT DISTINCT source_path FROM graph_dependencies "
        "WHERE lookup_key = ? AND source_path > ? ORDER BY source_path LIMIT ?",
        (name_mention_dependency_key(key), after, size),
    )]


# ---------------------------------------------------------------------- store mode


class StoreCandidates:
    """The store's name candidates: its lexical index, or a scan of its catalogue while that is not current."""

    def __init__(self, conn: Connection, root: Path) -> None:
        self.conn, self.root = conn, root
        self._indexed: bool | None = None

    def seek(self, key: str, after: str, size: int) -> list[tuple[str, str]] | None:
        from .. import lexstore

        if self._indexed is None:
            self._indexed = lexstore.name_mention_index_ready(self.conn)
        if not self._indexed:
            return None
        # A rowid seek is indexed. A rewritten row moves only when its graph re-derives with the
        # current names. A position from the scan starts the seek over. Padded, so that positions
        # order as their rowids do.
        held = int(after.removeprefix("index:")) if after.startswith("index:") else 0
        return [(path, f"index:{rowid:020d}") for rowid, path in lexstore.name_mention_candidates(
            self.conn, key, after=held, limit=size, indexed=True,
        )]

    def scan(self, after: str, size: int) -> list[tuple[str, str]]:
        from .. import lexstore

        held = int(after.removeprefix(SCAN)) if after.startswith(SCAN) else 0
        # Padded, so that positions order as their rowids do.
        return [(path, f"{SCAN}{rowid:020d}") for rowid, path in lexstore.name_mention_candidates(
            self.conn, "", after=held, limit=size, indexed=False,
        )]

    def sources(self, paths: Sequence[str]) -> Mapping[str, str]:
        from . import read

        texts: dict[str, str] = {}
        for start in range(0, len(paths), read.KEYS_PER_QUERY):
            batch = list(paths[start : start + read.KEYS_PER_QUERY])
            texts.update((path, bytes(body).decode("utf-8", "replace")) for path, body in self.conn.execute(
                f"SELECT path, body FROM store_pages WHERE path IN ({', '.join('?' * len(batch))})", batch,
            ))
        for path in paths:
            # A file that the store does not own is read where its rows came from.
            if path not in texts and (found := read.page_source(self.conn, self.root, path)) is not None:
                texts[path] = found[0].decode("utf-8", "replace")
        return texts


def entity_paths(paths: Sequence[str]) -> list[str]:
    """The paths among ``paths`` where an Entity page lives."""
    from .. import entity_recurrence

    prefix = entity_recurrence.entities_prefix()
    return [path for path in paths if path.startswith(prefix)]


def canonical_name_spellings(conn: Connection, root: Path, entities: Sequence[str]) -> dict[str, frozenset[str]]:
    """The names of the Entities at ``entities`` (``entity_paths``), read from this transaction's canonical image."""
    from .. import name_mentions

    if not entities:
        return {}
    rows = conn.execute(
        "SELECT path, frontmatter_json FROM store_pages WHERE path IN (SELECT value FROM json_each(?))",
        (json.dumps(list(entities)),),
    )
    index = name_mentions.index_frontmatter(
        root, ((path, json.loads(frontmatter or "{}")) for path, frontmatter in rows),
    )
    return dict(index.names_by_path)


def retain(
    conn: Connection, entities: Sequence[str],
    before: Mapping[str, frozenset[str]], after: Mapping[str, frozenset[str]],
) -> None:
    """Renew the Entity name generation for a commit that touches ``entities``, and walk again each
    name key whose Entity it changed; every other key keeps its progress."""
    from ..name_mentions import changed_spellings

    if not entities:
        return
    # Every commit at an Entity path renews the generation, so no derivation reads a stale name index.
    bump_entity_generation(conn)
    changed = changed_spellings(before, after)
    if not changed or not present(conn):
        # Without the table the owner pass has not run at this build's generation, so its first
        # batch starts over and re-derives every page with the current names.
        return
    # The owner pass keeps its cursor: the pages it has not reached derive with the current names,
    # and the walk finds the pages it has passed. A changed key starts again: its old position may
    # have passed pages that now mention it.
    restart(conn, changed)


def bump_entity_generation(conn: Connection) -> None:
    conn.execute(
        "INSERT INTO store_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (ENTITY_NAMES, uuid.uuid4().hex),
    )


def entity_generation(conn: Connection) -> str | None:
    """The store's Entity name generation, recorded now when it has none; None on a connection that
    cannot hold one (a staged comparison), whose names are then built fresh."""
    try:
        row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (ENTITY_NAMES,)).fetchone()
        if row is not None:
            return row[0]
        bump_entity_generation(conn)
        row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (ENTITY_NAMES,)).fetchone()
    except OperationalError:
        return None
    return None if row is None else row[0]


#: The Entity name index of each recent store, by root, with the generation it was built at.
_NAMES_CAP = 8
_NAMES: OrderedDict[Path, tuple[str, NameIndex]] = OrderedDict()
_NAMES_LOCK = threading.Lock()


def cached_names(root: Path, generation: str | None) -> NameIndex | None:
    if generation is None:
        return None
    with _NAMES_LOCK:
        held = _NAMES.get(root)
        if held is None or held[0] != generation:
            return None
        _NAMES.move_to_end(root)
        return held[1]


def remember_names(root: Path, generation: str | None, names: NameIndex) -> None:
    if generation is None:
        return
    with _NAMES_LOCK:
        _NAMES[root] = (generation, names)
        _NAMES.move_to_end(root)
        while len(_NAMES) > _NAMES_CAP:
            _NAMES.popitem(last=False)
