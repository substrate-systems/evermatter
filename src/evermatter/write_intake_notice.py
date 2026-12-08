"""The count-only save notice for owner replies from the serving process.

The notice counts the caller's unresolved saves in two groups: failed saves (failed rows whose
outcome is known, and kept rows past their grace) and saves not confirmed (outcome-unknown rows).
It adds a line while the caller's scope or the cell is at a kept cap. It names no title, reference
or argument, so a reply needs no login or disclosure check to carry it, and it records no delivery.

The counts come from count rows that the intake's own triggers keep in the same transaction as
each change, whichever process makes it: the receipt counts, the kept totals and the
outcome-unknown counts. So the serving process records no transition itself and never recounts
rows. It caches each caller's counts with the grace deadlines of its kept rows, and reads them
again only after `PRAGMA data_version` shows a commit. A kept row joins the failed group when its
grace ends with no store read. A read is a few point reads and one read of the kept rows still in
their grace, which the kept caps bound, under a short time bound.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

NOTICE_KEY = "save_notice"
FULL_LINE = "Kept saves are full; review them to keep new ones."
UNKNOWN_LINE = "Evermatter could not check for failed saves; see review."
#: A reply waits at most this long for another reply's count read, then uses the last counts.
_LOCK_SECONDS = 0.01
#: The bound of one count read: past it the read fails and the last counts stand.
_READ_SECONDS = 0.05
#: A failed read is tried again after 1 s, doubling to 30 s. The last counts stand for 60 s after
#: the first failure; then the counts are unknown until a read succeeds.
_RETRY_FIRST_SECONDS, _RETRY_MOST_SECONDS, _UNKNOWN_AFTER_SECONDS = 1.0, 30.0, 60.0
#: Callers whose counts one process keeps; past it the cache starts again.
_CACHED_CALLERS = 1024


@dataclass(frozen=True, slots=True)
class Counts:
    failed: int = 0
    unconfirmed: int = 0
    full: bool = False
    unknown: bool = False


def lines(counts: Counts) -> list[str]:
    """The notice's lines for `counts`; none when nothing is unresolved and no cap is full."""
    if counts.unknown:
        return [UNKNOWN_LINE]
    groups = []
    if counts.failed:
        groups.append("1 save failed" if counts.failed == 1 else f"{counts.failed} saves failed")
    if counts.unconfirmed:
        groups.append("1 save not confirmed" if counts.unconfirmed == 1
                      else f"{counts.unconfirmed} saves not confirmed")
    found = [", ".join(groups) + "; see review."] if groups else []
    return [*found, FULL_LINE] if counts.full else found


@dataclass(frozen=True, slots=True)
class _Read:
    """One caller's count rows at one store version, with the grace deadlines of its kept rows."""

    failed: int
    unconfirmed: int
    open_kept: int
    #: When each open kept row still in its grace was named, as the read found them.
    told: tuple[float, ...]
    full: bool

    def counts(self, now: float) -> Counts:
        from .write_intake_kept import GRACE_SECONDS

        in_grace = sum(1 for told_at in self.told if told_at > now - GRACE_SECONDS)
        return Counts(failed=self.failed + self.open_kept - in_grace, unconfirmed=self.unconfirmed,
                      full=self.full)


class _Counter:
    """One vault's cached counts in this process, read on one connection of its own."""

    def __init__(self, vault_root: Path) -> None:
        self.vault_root = vault_root
        self.lock = threading.Lock()
        self.conn: sqlite3.Connection | None = None
        self.opened: tuple[int, int] | None = None
        self.observed_store = False
        #: Each caller's last read, with the `data_version` it was read at on the open connection.
        self.cached: dict[tuple[str, ...], tuple[int | None, _Read]] = {}
        self.failed_since: float | None = None
        self.retry_at = 0.0
        self.delay = _RETRY_FIRST_SECONDS

    def counts(self, scopes: tuple[str, ...]) -> Counts | None:
        if not self.lock.acquire(timeout=_LOCK_SECONDS):
            return self._last(self.cached.get(scopes), time.monotonic())
        try:
            return self._counts(scopes)
        finally:
            self.lock.release()

    def _counts(self, scopes: tuple[str, ...]) -> Counts | None:
        from . import write_intake

        now = time.monotonic()
        deadline = now + _READ_SECONDS
        hit = self.cached.get(scopes)
        if now < self.retry_at:
            return self._last(hit, now)
        try:
            conn = self._current(deadline)
            if conn is None:
                return None
            write_intake._limit_sqlite_work(conn, deadline)  # noqa: SLF001
            try:
                version = conn.execute("PRAGMA data_version").fetchone()[0]
                current = self.cached.get(scopes)
                if current is None or current[0] != version:
                    conn.execute("BEGIN")
                    current = (version, _read(conn, scopes))
                if time.monotonic() >= deadline:
                    raise TimeoutError("save notice refresh timed out")
            finally:
                conn.set_progress_handler(None, 0)
                if conn.in_transaction:
                    conn.rollback()
            if current is not hit:
                if len(self.cached) >= _CACHED_CALLERS:
                    self.cached.clear()
                self.cached[scopes] = current
        except Exception:  # noqa: BLE001 - an unreadable intake shows as unknown
            log.debug("the save notice could not read the intake", exc_info=True)
            self.failed_since = self.failed_since if self.failed_since is not None else now
            self.retry_at = now + self.delay
            self.delay = min(self.delay * 2, _RETRY_MOST_SECONDS)
            self._close()
            return self._last(hit, now)
        self.failed_since, self.retry_at, self.delay = None, 0.0, _RETRY_FIRST_SECONDS
        return current[1].counts(time.time())

    def _current(self, deadline: float) -> sqlite3.Connection | None:
        """Return the read connection, or no store if this counter has never found one."""
        from . import write_intake

        try:
            stat = os.stat(write_intake.store_path(self.vault_root))
        except FileNotFoundError:
            if self.observed_store:
                raise
            return None
        self.observed_store = True
        if self.conn is None or self.opened != (stat.st_dev, stat.st_ino):
            self._close()
            self.conn = write_intake.connect(self.vault_root, mode="read", deadline=deadline)
            self.conn.isolation_level = None
            # A lock wait on each statement would spend the same deadline repeatedly.
            self.conn.execute("PRAGMA busy_timeout=0")
            self.opened = (stat.st_dev, stat.st_ino)
        return self.conn

    def _close(self) -> None:
        if self.conn is not None:
            self.conn.close()
        self.conn, self.opened = None, None
        # Another connection's `data_version` is not comparable: every caller reads again.
        self.cached = {scopes: (None, read) for scopes, (_version, read) in self.cached.items()}

    def _last(self, hit: tuple[int | None, _Read] | None, now: float) -> Counts:
        """Reuse a recent positive notice. Only a fresh read can establish silence."""
        failing = now - self.failed_since if self.failed_since is not None else None
        if hit is not None and (failing is None or failing < _UNKNOWN_AFTER_SECONDS):
            counts = hit[1].counts(time.time())
            if counts.failed or counts.unconfirmed or counts.full:
                return counts
        return Counts(unknown=True)


def _read(conn: sqlite3.Connection, scopes: tuple[str, ...]) -> _Read:
    """The scopes' count rows in one read transaction, under the read bound."""
    from . import write_intake, write_intake_access, write_intake_kept

    told_before = time.time() - write_intake_kept.GRACE_SECONDS
    failed = unconfirmed = open_kept = 0
    told: list[float] = []
    full = False
    if not write_intake_access.indexed(conn):
        raise sqlite3.OperationalError("intake receipt count projection is incomplete")
    if not write_intake_kept.ready(conn):
        raise sqlite3.OperationalError("intake kept count formula is out of date")
    limits = write_intake_kept.Limits.configured()
    for scope in scopes:
        # The receipt counts hold every failed row of the scope, outcome-unknown ones included.
        failed += conn.execute(
            "SELECT COALESCE(SUM(n), 0) FROM intake_receipt_counts "
            "WHERE scope = ? AND state = ?", (scope, write_intake.FAILED),
        ).fetchone()[0]
        unknown = conn.execute(
            "SELECT COALESCE(SUM(n), 0) FROM intake_unknown_counts WHERE scope = ?", (scope,),
        ).fetchone()[0]
        failed, unconfirmed = failed - unknown, unconfirmed + unknown
        totals = write_intake_kept._totals(conn, scope)  # noqa: SLF001
        full = full or write_intake_kept._full(limits, *totals, 1) is not None  # noqa: SLF001
        row = conn.execute(
            "SELECT open_kept FROM intake_kept_totals WHERE scope = ?", (scope,),
        ).fetchone()
        scope_open = row[0] if row is not None else 0
        if scope_open > 0:
            open_kept += scope_open
            # A literal state, not a parameter: SQLite uses a partial index only for its own
            # predicate.
            told += [told_at for (told_at,) in conn.execute(
                "SELECT told_at FROM intake INDEXED BY intake_kept_grace WHERE scope = ? "
                "AND state = 'kept' AND superseded_at IS NULL AND told_at > ? LIMIT ?",
                (scope, told_before, scope_open),
            )]
    return _Read(failed=max(0, failed), unconfirmed=unconfirmed, open_kept=open_kept,
                 told=tuple(told), full=full)


_COUNTERS: dict[Path, _Counter] = {}
_COUNTERS_LOCK = threading.Lock()


def _counter(vault_root: Path) -> _Counter:
    root = Path(vault_root).resolve()
    with _COUNTERS_LOCK:
        counter = _COUNTERS.get(root)
        if counter is None:
            counter = _COUNTERS[root] = _Counter(root)
        return counter


def save_notice(vault_root: Path, who: Any) -> str | None:
    """The notice for caller `who` of the serving process, or None when it hears nothing.

    The notice requires a drainer, a direct owner and a way for the person to review a save.
    """
    from . import write_intake, write_intake_kept

    if write_intake.drainer_for(vault_root) is None or not write_intake_kept.person_parts_on():
        return None
    if write_intake.unverified_acceptance():
        # The notice counts the caller's other saves, which a login the service could not verify may not learn.
        return None
    scopes = write_intake._unsettled_scopes(who)  # noqa: SLF001
    if not scopes:
        return None
    counts = _counter(vault_root).counts(scopes)
    found = lines(counts) if counts is not None else []
    return "\n".join(found) if found else None


def with_save_notice(result: Any, notice: str | None) -> Any:
    """`result` with `notice` as its `save_notice`; a reply that is no object stays as it is."""
    if notice is None or not isinstance(result, Mapping) or NOTICE_KEY in result:
        return result
    return {**result, NOTICE_KEY: notice}
