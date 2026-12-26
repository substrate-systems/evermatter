"""The session-emission ledger and the custody mark, in one SQLite file per vault that every process of a service shares.

The ledger records what each conversation was last told (``due_state``). The custody mark records that the worker
has seen pending custody for the vault (``pending_recall``). The read engine runs in its own process, so it reads
the mark from this file inside each read window, and the read door claims against the ledger from its own process.

Only a worker with a read door beside it uses the file (``runtime_state.worker_directory``). Any other worker keeps
its in-process state. The file is derived presentation state, so:

- a worker restart or upgrade keeps it, which keeps a conversation from being told the same thing again;
- the service manager removes it when the service starts (``runtime_state.clear_emission``), so a new service
  forgets what its conversations were told, and forgets the custody mark with it;
- a claim never waits. A file that another process holds for writing, or one that cannot be read, is a lost
  claim: the caller delivers nothing and the conversation is told on its next turn.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final, TypeVar

from . import runtime_state

log = logging.getLogger(__name__)

#: How many (session, audience, vault, scope) entries one vault's ledger holds. The oldest entry goes first.
EMISSION_CAP: Final = 512
#: The table the read engine reads its custody mark from (``native/read-engine/src/store.rs``): any row means
#: the worker has seen custody.
CUSTODY_TABLE: Final = "custody"
_EMISSION_TABLE: Final = "emission"
#: How long ``note_custody`` waits for a file that another process holds.
CUSTODY_WAIT_SECONDS: Final = 1.0

_T = TypeVar("_T")


class Shared:
    """One vault's ledger file, through this process's own connection."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None
        self._pid = os.getpid()

    def _open(self) -> sqlite3.Connection:
        # A forked child must not use its parent's handle: drop it without closing it.
        if self._connection is not None and self._pid == os.getpid():
            return self._connection
        self._connection, self._pid = None, os.getpid()
        connection = sqlite3.connect(self._path, timeout=0, isolation_level=None, check_same_thread=False)
        try:
            # WAL keeps readers (the engine, a probe) out of the writers' way. The mode is stored in the file.
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(f"CREATE TABLE IF NOT EXISTS {_EMISSION_TABLE} (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            connection.execute(f"CREATE TABLE IF NOT EXISTS {CUSTODY_TABLE} (observed INTEGER PRIMARY KEY)")
            connection.execute("COMMIT")
        except sqlite3.Error:
            connection.close()
            raise
        self._connection = connection
        return connection

    def _write(self, work: Callable[[sqlite3.Connection], _T], lost: _T) -> _T:
        """Run ``work`` in one write transaction; ``lost`` when another process holds the file or it fails."""
        with self._lock:
            try:
                connection = self._open()
                connection.execute("BEGIN IMMEDIATE")
            except sqlite3.Error as error:
                self._report(error)
                return lost
            try:
                result = work(connection)
                connection.execute("COMMIT")
                return result
            except sqlite3.Error as error:
                with contextlib.suppress(sqlite3.Error):
                    connection.execute("ROLLBACK")
                self._report(error)
                return lost

    def _read(self, query: str, parameters: tuple[str, ...], default: _T) -> _T:
        with self._lock:
            try:
                row = self._open().execute(query, parameters).fetchone()
            except sqlite3.Error as error:
                self._report(error)
                return default
        return default if row is None else row[0]

    def _report(self, error: Exception) -> None:
        # A busy file is the ordinary lost claim; anything else is worth a line.
        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            log.warning("session emission file %s is unusable: %s", self._path, error)

    @staticmethod
    def _encode(key: tuple[str, ...]) -> str:
        return json.dumps(key, separators=(",", ":"))

    def get(self, key: tuple[str, ...]) -> str | None:
        """What the key was last told; None when nothing, and when the file cannot be read."""
        return self._read(f"SELECT v FROM {_EMISSION_TABLE} WHERE k = ?", (self._encode(key),), None)

    def _held(self, connection: sqlite3.Connection, encoded: str) -> str | None:
        row = connection.execute(f"SELECT v FROM {_EMISSION_TABLE} WHERE k = ?", (encoded,)).fetchone()
        return None if row is None else row[0]

    def _put(self, connection: sqlite3.Connection, encoded: str, digest: str) -> bool:
        """Record ``digest``; False when the key already held it. The oldest entry makes room at the cap."""
        if self._held(connection, encoded) == digest:
            return False
        if connection.execute(f"SELECT count(*) FROM {_EMISSION_TABLE}").fetchone()[0] >= EMISSION_CAP:
            connection.execute(
                f"DELETE FROM {_EMISSION_TABLE} WHERE rowid = (SELECT min(rowid) FROM {_EMISSION_TABLE})"
            )
        # An update keeps the entry's rowid, so it keeps its place in the order of age.
        connection.execute(
            f"INSERT INTO {_EMISSION_TABLE} (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v",
            (encoded, digest),
        )
        return True

    def remember(self, key: tuple[str, ...], digest: str) -> bool:
        """Record what the key was told; False when it already held it, and when another process holds the file."""
        encoded = self._encode(key)
        return self._write(lambda connection: self._put(connection, encoded, digest), False)

    def claim(self, key: tuple[str, ...], value: str, previous: str | None) -> bool:
        """Replace the key's value only while it is still ``previous``: one compare-and-set, never a wait."""
        encoded = self._encode(key)

        def work(connection: sqlite3.Connection) -> bool:
            return self._held(connection, encoded) == previous and self._put(connection, encoded, value)

        return self._write(work, False)

    def release(self, key: tuple[str, ...], value: str, previous: str | None) -> bool:
        """Give a won claim back: put ``previous`` where ``value`` is, only while ``value`` is still there.

        False when the claim is not the key's value any more, and when another process holds the file: the
        claim then stands, and the conversation is not told again until its totals change.
        """
        encoded = self._encode(key)

        def work(connection: sqlite3.Connection) -> bool:
            if self._held(connection, encoded) != value:
                return False
            if previous is None:
                connection.execute(f"DELETE FROM {_EMISSION_TABLE} WHERE k = ?", (encoded,))
            else:
                connection.execute(f"UPDATE {_EMISSION_TABLE} SET v = ? WHERE k = ?", (previous, encoded))
            return True

        return self._write(work, False)

    def note_custody(self) -> bool:
        """Record that this worker has seen pending custody for the vault; False when the file would not take it.

        Unlike a claim this waits, up to ``CUSTODY_WAIT_SECONDS``, for another process that holds the file: a mark
        that is lost reads as custody never seen, and the read engine would then accept an empty generation as
        settled. The worker is the only writer of the mark, and the others hold the file for microseconds.
        """

        def mark(connection: sqlite3.Connection) -> bool:
            connection.execute(f"INSERT OR IGNORE INTO {CUSTODY_TABLE} VALUES (1)")
            return True

        deadline = time.monotonic() + CUSTODY_WAIT_SECONDS
        while not self._write(mark, False):
            if time.monotonic() >= deadline:
                log.warning("custody mark in %s was not recorded", self._path)
                return False
            time.sleep(0.01)
        return True

    def custody_observed(self) -> bool:
        """Whether custody was seen; a file that cannot be read says it was, because lost custody must not pass."""
        return bool(self._read(f"SELECT EXISTS(SELECT 1 FROM {CUSTODY_TABLE})", (), True))

    def reset(self) -> None:
        """Forget every conversation's entry. For tests and a deliberate session reset; the custody mark stays."""
        self._write(lambda connection: connection.execute(f"DELETE FROM {_EMISSION_TABLE}"), None)


_REGISTRY_LOCK = threading.Lock()
#: One handle per file: two handles in one process would contend for the file's write lock with each other.
_BY_FILE: dict[Path, Shared] = {}
#: Each spelling of a vault root that a caller has used, so that a call does not resolve the path again.
_BY_SPELLING: dict[tuple[str, str], Shared] = {}


def shared(vault_root: os.PathLike[str] | str | None, *, custody: bool = False) -> Shared | None:
    """The vault's shared file, or None when this worker keeps its state in process.

    That is the case for a worker without a read door beside it, and for a call that names no vault.
    """
    if not vault_root:
        return None
    if custody:
        from . import read_gate

        runtime = read_gate.directory()
    else:
        runtime = runtime_state.worker_directory()
    if runtime is None:
        return None
    spelling = (os.fspath(runtime), os.fspath(vault_root))
    with _REGISTRY_LOCK:
        found = _BY_SPELLING.get(spelling)
        if found is None:
            try:
                path = runtime_state.vault_file(runtime_state.EMISSION_FILE, vault_root, runtime, create=True)
            except OSError as error:
                log.warning("session emission folder for %s cannot be made: %s", vault_root, error)
                return None
            if path is None:
                return None
            found = _BY_SPELLING[spelling] = _BY_FILE.setdefault(path, Shared(path))
        return found


def reset() -> None:
    """Forget every conversation's entry in every vault file this process has opened."""
    with _REGISTRY_LOCK:
        files = list(_BY_FILE.values())
    for found in files:
        found.reset()


def custody_mark_file(vault_root: os.PathLike[str] | str) -> str | None:
    """The file the read engine reads the custody mark from, or None when this worker keeps it in process."""
    from . import read_gate

    path = runtime_state.vault_file(runtime_state.EMISSION_FILE, vault_root, read_gate.directory())
    return None if path is None else os.fspath(path)
