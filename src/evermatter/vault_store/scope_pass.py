"""The scope-set pass: derives the stored scope sets that no commit wrote or that an epoch move made old.

OpenSpec join-page-visibility-in-the-store, D2. The store thread runs it as a scheduler tick, one
bounded transaction at a time, beside the registry pass (`rederive`) and never during it. It covers
every page that has no current resolved row. Its order is the queue that parent commits fill, then
the rows that inherit, then the plain rows. A row that stays unresolved is tried again on a doubling
delay that stops at ten minutes. A queue entry or an epoch move starts that delay over.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection

from ..governance import page_admission, scope_sets
from . import read, rederive, sensitivity_lineage

#: Rows one batch derives: twice the registry pass's batch, because a stored row derives in memory from
#: stored facts where a registry batch derives whole pages. A request then waits for one short transaction.
BATCH_ROWS = 2 * rederive.BATCH_PAGES
#: The wait before the first sweep over unresolved rows, as the runtime waits to retry a missing derived source.
RETRY_FIRST_SECONDS = 2.0
#: The longest wait between two sweeps (D2): a page that stays unresolved costs at most six evaluations an hour.
RETRY_CAP_SECONDS = 600.0

#: The record's three phases, a closed set that this module's order fixes: the rows that inherit, then the
#: plain rows, then the pass is done for its epoch and only retries remain.
INHERITING = "inheriting"
PLAIN = "plain"
DONE = "done"


@dataclass(slots=True)
class Retry:
    """When the rows that stayed unresolved are next tried, kept in memory.

    One delay serves the whole vault (D2): the pass keeps no state for each page, and a sweep rewrites each
    row it tries. A restart tries them at once and starts the delay over, which costs one sweep and never a wrong answer.
    """

    delay: float = RETRY_FIRST_SECONDS
    due: float = 0.0
    #: Where the running sweep continues: the last path it tried.
    after: str = ""
    epoch: str | None = None

    def reset(self) -> None:
        """A queue entry or an epoch move: the next sweep is due now and the delay starts over."""
        self.delay, self.due, self.after = RETRY_FIRST_SECONDS, 0.0, ""

    def failed(self, now: float) -> None:
        """A sweep that left rows unresolved: the next one waits, twice as long as the last up to the cap."""
        self.due, self.after = now + self.delay, ""
        self.delay = min(self.delay * 2, RETRY_CAP_SECONDS)

    def wait(self, now: float) -> float:
        return max(0.0, self.due - now)


@dataclass(frozen=True, slots=True)
class _Record:
    """The pass's cursor in `store_meta`: the epoch it covers, its phase and the last row it reached."""

    epoch: str | None
    phase: str
    after: tuple[str, str]


def _load(conn: Connection) -> _Record:
    row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (rederive.SCOPE_PASS,)).fetchone()
    try:
        recorded = json.loads(row[0])
        after = recorded["after"]
        if recorded["phase"] in (INHERITING, PLAIN, DONE) and len(after) == 2:
            return _Record(str(recorded["epoch"]), recorded["phase"], (str(after[0]), str(after[1])))
    except (TypeError, ValueError, KeyError):
        pass  # no record or an unreadable one starts the pass over: it costs time, never correctness
    return _Record(None, INHERITING, ("", ""))


def _save(tx: Connection, record: _Record) -> None:
    rederive._set(tx, rederive.SCOPE_PASS, json.dumps(
        {"epoch": record.epoch, "phase": record.phase, "after": list(record.after)}
    ))


def _due(
    conn: Connection, root: Path, retry: Retry, now: float
) -> tuple[str, scope_sets.Basis | None]:
    """The outcome and the basis the batch runs under."""
    if rederive.owner_schema_behind(conn, required_version=rederive.SCOPE_SETS_OWNER_VERSION):
        return rederive.IDLE, None  # the registry pass creates the tables and fills them
    if rederive.read(conn).state != rederive.CURRENT:
        return rederive.WAITING, None  # the registry pass derives every row itself
    basis = scope_sets.current_basis(root)
    if basis is None:
        return rederive.WAITING, None
    if basis.blocked:
        return rederive.IDLE, None  # no row can be written; the epoch and the queue bring the pass back on recovery
    if retry.epoch != basis.epoch:
        retry.reset()
        retry.epoch = basis.epoch
    if conn.execute("SELECT 1 FROM scope_set_queue LIMIT 1").fetchone() is not None:
        retry.reset()
        return rederive.READY, basis
    record = _load(conn)
    if record.epoch != basis.epoch or record.phase != DONE:
        return rederive.READY, basis
    if conn.execute("SELECT 1 FROM page_scope_set WHERE state = ? LIMIT 1", (scope_sets.UNRESOLVED,)).fetchone():
        return (rederive.READY if retry.wait(now) <= 0 else rederive.IDLE), basis
    return rederive.IDLE, basis


def pending(conn: Connection, root: Path, retry: Retry, *, now: float | None = None) -> str:
    """Whether a batch is owed: `idle`, `waiting` for the registry pass or `ready` to run.

    It reads only, so the store thread asks it on a plain read and opens its writer for a batch that
    can run, never for a tick with nothing to do. While only a retry waits it says `idle`, and
    `retry.wait` says for how long.
    """
    return _due(conn, root, retry, time.monotonic() if now is None else now)[0]


# The page the stored facts describe, with its body only when the facts cannot stand in for it.
_PAGES = """
SELECT p.path, p.sha256, a.simple, a.subject, CASE WHEN a.simple = 1 THEN NULL ELSE p.body END
FROM store_pages p
LEFT JOIN page_admission a ON a.path = p.path AND a.sha256 = p.sha256 AND a.facts_version = ?2
WHERE p.path IN (SELECT value FROM json_each(?1))
"""


def _refresh(tx: Connection, root: Path, basis: scope_sets.Basis, paths: list[str]) -> None:
    """Derive the row of each path from the store's bytes; a path the store no longer holds loses its row."""
    found: set[str] = set()
    for start in range(0, len(paths), read.KEYS_PER_QUERY):
        batch = paths[start:start + read.KEYS_PER_QUERY]
        chunk = json.dumps(batch)
        # Read classes and their generations together at the scope pass's snapshot.
        with sensitivity_lineage.reading(tx, root, batch if basis.policy.class_scope_ids else None):
            for path, sha256, simple, subject, body in tx.execute(_PAGES, (chunk, page_admission.FACTS_VERSION)).fetchall():
                found.add(path)
                if simple:
                    scope_sets.refresh_from_facts(tx, root, path, sha256, subject, basis)
                else:
                    scope_sets.refresh_row(tx, root, path, body, scope_sets.parsed_page(root, path, body), basis)
    tx.executemany("DELETE FROM page_scope_set WHERE path = ?", [(path,) for path in paths if path not in found])


_QUEUED = "SELECT path FROM scope_set_queue ORDER BY path LIMIT ?"
_INHERITING = """
SELECT inherit_path, path FROM page_scope_set
WHERE inherit_path IS NOT NULL AND (inherit_path, path) > (?1, ?2) AND (epoch != ?3 OR state = ?4)
ORDER BY inherit_path, path LIMIT ?5
"""
_PLAIN = """
SELECT p.path FROM store_pages p LEFT JOIN page_scope_set s ON s.path = p.path
WHERE p.path > ?1 AND (s.path IS NULL OR s.epoch != ?2) ORDER BY p.path LIMIT ?3
"""
_UNRESOLVED = "SELECT path FROM page_scope_set WHERE state = ?1 AND path > ?2 ORDER BY path LIMIT ?3"


def settle(
    root: Path, writer, retry: Retry, *, batch: int = BATCH_ROWS, now: float | None = None
) -> str:
    """Derive one batch of rows, or say why none can run.

    The batch takes the first source that has work: the queue, the rows that inherit, the plain rows, and
    last the rows that stayed unresolved. Each batch derives the rows after the cursor in path order, so a
    run that a restart cut and a run that nothing cut write the same rows.
    """
    now = time.monotonic() if now is None else now
    conn = writer.connection
    outcome, basis = _due(conn, root, retry, now)
    if outcome != rederive.READY or basis is None:
        return outcome
    # The scope rows and the pass's cursor are the vault store's own: a kept projection decision reads a collection's
    # rows, the policy and the view's bytes, never `page_scope_set`, `scope_set` or `scope_set_queue`.
    with writer.handle.transaction(collection_free=True) as tx:
        # Every batch may change the rows that a page view reads, with no revision of its own (`rederive.SCOPE_ROWS`).
        tx.execute(
            "INSERT INTO store_meta(key, value) VALUES (?, '1') "
            "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1",
            (rederive.SCOPE_ROWS,),
        )
        record = _load(tx)
        if record.epoch != basis.epoch:
            record = _Record(basis.epoch, INHERITING, ("", ""))
        queued = [path for (path,) in tx.execute(_QUEUED, (batch,))]
        if queued:
            _refresh(tx, root, basis, queued)
            tx.executemany("DELETE FROM scope_set_queue WHERE path = ?", [(path,) for path in queued])
            _save(tx, record)
            return rederive.ADVANCED
        if record.phase == INHERITING:
            rows = tx.execute(
                _INHERITING, (*record.after, basis.epoch, scope_sets.UNRESOLVED, batch)
            ).fetchall()
            _refresh(tx, root, basis, [path for _, path in rows])
            if len(rows) < batch:
                record = _Record(basis.epoch, PLAIN, ("", ""))
            else:
                record = _Record(basis.epoch, INHERITING, (rows[-1][0], rows[-1][1]))
        elif record.phase == PLAIN:
            paths = [path for (path,) in tx.execute(_PLAIN, (record.after[1], basis.epoch, batch))]
            _refresh(tx, root, basis, paths)
            if len(paths) < batch:
                # The pass has visited every page for this epoch, the pages that get no row by design among them.
                record = _Record(basis.epoch, DONE, ("", ""))
                scope_sets.prune(tx)
            else:
                record = _Record(basis.epoch, PLAIN, ("", paths[-1]))
        else:
            paths = [path for (path,) in tx.execute(_UNRESOLVED, (scope_sets.UNRESOLVED, retry.after, batch))]
            _refresh(tx, root, basis, paths)
            if len(paths) == batch:
                retry.after = paths[-1]
            elif tx.execute(
                "SELECT 1 FROM page_scope_set WHERE state = ? LIMIT 1", (scope_sets.UNRESOLVED,)
            ).fetchone() is not None:
                retry.failed(now)
            else:
                retry.reset()
        _save(tx, record)
        return rederive.ADVANCED if record.phase != DONE or retry.after else rederive.DONE
