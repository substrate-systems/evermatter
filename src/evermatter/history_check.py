"""Once a day, check the history of every collection from its first event, beside the requests.

What `collection_store.history` proved once is not read again while the service runs. So a row that the disk, or a
program that went around SQLite, changes after that stays unseen behind the proof. This check reads all of it again. Where
a history no longer holds, it drops the proof, writes the fault to the log and shows it in the service's status
(`status`). It repairs nothing.

It runs in the service, always, on a thread and a read-only connection of its own. Its store reads are short
transactions with a rest after each one, and it gives way to requests for a bounded part of its time
(`foreground_priority.bulk`), so it also gets to the end beside requests that never stop. The thread keeps its normal
priority: one at a low priority could lose the processor while it holds the interpreter, and a request would wait for that.

`save_audit` checks histories each day as well, but only those with saves that it judged, where its setting is on, and
never on Cloud.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

from . import foreground_priority, private_state, service_standby, state_paths
from .governance.principal import owner_local_thread

log = logging.getLogger(__name__)

STORE_DIRNAME, RECORD_STEM, SCHEMA = "history-check", "status", 1
#: How long after its end a check is due again, and from when on the status calls it overdue.
DUE_SECONDS, OVERDUE_SECONDS = 86_400.0, 2 * 86_400.0
#: How long the service runs before its first check, and how often it then asks whether one is due.
START_SECONDS, POLL_SECONDS = 60.0, 300.0
#: How long one read transaction goes on before it ends at the next event or row, and the rest after it.
PIECE_SECONDS, REST_SECONDS = 0.02, 0.08
#: The most faults that the record names.
NAMED = 20


class _StoreReplaced(Exception):
    """The path names another store file than the one that is being checked."""


class _Check:
    """One pass over the store at ``path``."""

    def __init__(self, vault: Path, path: Path, stop: threading.Event, found: Callable[[dict[str, Any]], None]) -> None:
        self.vault, self.path, self.stop, self.found = vault, path, stop, found
        self.longest = 0.0

    def run(self) -> int:
        """Check the whole store, and return how many collections that were."""
        from .collection_store import connection, history

        self.identity = connection._file_identity(self.path)
        with closing(connection.open_reader(self.path)) as self.conn:
            proofs, checked, cid = history.PrefixProofs(), 0, ""
            # Where a row cannot be read at all, the fault names the first event of that read.
            self._whole(None, partial(self._chain, proofs), lambda: proofs.store[0] + 1)
            while (cid := self._read(partial(self._after, cid))) is not None:
                at = history.Position()
                self._whole(cid, partial(self._collection, cid, at), partial(getattr, at, "commit_seq"))
                checked += 1
            self._same_file(connection)
            return checked

    def _after(self, cid: str) -> str | None:
        row = self.conn.execute("SELECT collection_id FROM collections WHERE collection_id>? ORDER BY collection_id LIMIT 1",
                                (cid,)).fetchone()
        return None if row is None else row[0]

    def _chain(self, proofs: Any, stop: Callable[[], bool]) -> bool:
        from .collection_store import history

        asked = iter((False,))  # the first entry of a piece is checked however late it is
        try:
            history.verify_chain(self.conn, proofs, pause=lambda: next(asked, True) and stop())
        except history.Paused:
            return False
        return True

    def _collection(self, cid: str, at: Any, stop: Callable[[], bool]) -> bool:
        from .collection_store import history

        if self.conn.execute("SELECT 1 FROM collections WHERE collection_id=?", (cid,)).fetchone() is None:
            return True  # it went between two pieces
        return history.verify_piece(self.conn, cid, at, stop=stop)

    def _whole(self, cid: str | None, piece: Callable[[Callable[[], bool]], bool], commit_seq: Callable[[], int | None]) -> None:
        """Run ``piece`` until it ends, each time in a read transaction of its own, and report the fault that it raises."""
        from .collection_store import connection, history, runtime

        while True:
            try:
                if self._read(lambda: piece(self._limit())):
                    return
            except Exception as error:  # noqa: BLE001 - a history that cannot be read stops no other
                if not history.is_read_fault(error):
                    raise
                self._same_file(connection)
                runtime.distrust_history(self.vault, cid)
                at = getattr(error, "commit_seq", None)
                self.found({"collection": cid, "kind": getattr(error, "sqlite_errorname", None) or type(error).__name__,
                            "commit_seq": commit_seq() if at is None else at})
                return
            # Outside the block above: the stop that these raise is no fault.
            foreground_priority.yield_to_foreground()
            self.stop.wait(REST_SECONDS)
            foreground_priority.check_cancelled()

    def _same_file(self, connection: Any) -> None:
        if connection._file_identity(self.path) != self.identity:
            raise _StoreReplaced

    def _limit(self) -> Callable[[], bool]:
        ends = time.monotonic() + PIECE_SECONDS
        return lambda: time.monotonic() >= ends

    def _read(self, work: Callable[[], Any]) -> Any:
        """Run ``work`` in one read transaction."""
        from .collection_store import connection

        with connection.pinned_read(self.path, "history check"):
            began = time.monotonic()
            self.conn.execute("BEGIN")
            try:
                return work()
            finally:
                if self.conn.in_transaction:  # an error of the disk can end it
                    self.conn.execute("ROLLBACK")
                self.longest = max(self.longest, time.monotonic() - began)


def check_now(vault: Path, *, stop: threading.Event | None = None) -> dict[str, Any] | None:
    """Check every history of ``vault``'s store now and return the record of it, or None where there is no store."""
    from .collection_store import connection

    path, stop = connection.store_path(vault), stop or threading.Event()
    if not path.is_file():
        return None
    before, began, faults, count = _record(vault) or {}, time.monotonic(), [], 0

    def found(fault: dict[str, Any]) -> None:
        nonlocal count
        count += 1
        if count <= NAMED:
            faults.append(fault)
        # Neither the message nor the traceback: an error of the store can quote stored text.
        log.error("the history of %s does not hold at commit_seq %s (%s)",
                  "the store's chain" if fault["collection"] is None else f"collection {fault['collection']}",
                  fault["commit_seq"], fault["kind"])
        # At once, because a check that a restart ends would otherwise keep what it found to itself.
        _keep(vault, {**before, "faults": faults, "fault_count": count, "fault_at": time.time()})

    check = _Check(vault, path, stop, found)
    with foreground_priority.bulk(stop=stop):
        checked = check.run()
    record = {"finished_at": time.time(), "collections": checked, "seconds": round(time.monotonic() - began, 3),
              "longest_read_seconds": round(check.longest, 3), "faults": faults, "fault_count": count,
              "fault_at": time.time() if count else before.get("fault_at")}
    _keep(vault, record)
    return record


# --- the record ---------------------------------------------------------------------------------

#: The record of each vault that this process wrote, which also stands where the disk refuses it.
_KEPT: dict[Path, dict[str, Any]] = {}


def _record(vault: Path) -> dict[str, Any] | None:
    """The record of the last check, or None when there is none or it cannot be read."""
    if (kept := _KEPT.get(Path(vault).resolve())) is not None:
        return kept
    try:
        record = json.loads((state_paths.vault_state_dir(vault) / STORE_DIRNAME / f"{RECORD_STEM}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and record.get("schema") == SCHEMA else None


def _keep(vault: Path, record: dict[str, Any]) -> None:
    record = {**record, "schema": SCHEMA}
    _KEPT[Path(vault).resolve()] = record
    try:
        private_state.write_record(private_state.store(vault, STORE_DIRNAME), RECORD_STEM, record, temp_suffix=f".{os.getpid()}.tmp")
    except Exception as error:  # noqa: BLE001 - the record stays in memory, and the check goes on
        log.warning("the record of the history check could not be written (%s)", type(error).__name__)


def due(record: dict[str, Any] | None, now: float) -> bool:
    """Whether the next check is due. A record from the future, which a wrong clock wrote, does not keep it off."""
    finished = (record or {}).get("finished_at")
    return finished is None or not 0 <= now - finished < DUE_SECONDS


def _day(moment: float | None) -> str | None:
    return None if moment is None else dt.datetime.fromtimestamp(moment, dt.UTC).date().isoformat()


def status(vault_root: Path | None) -> dict[str, Any]:
    """When the last check ended, what it found, and why one since then did not end. It names a collection by its identifier alone."""
    record = (None if vault_root is None else _record(Path(vault_root))) or {}
    finished, count = record.get("finished_at"), record.get("fault_count", 0)
    at = None if finished is None else dt.datetime.fromtimestamp(finished, dt.UTC).isoformat(timespec="seconds")
    if count:
        summary = (f"{count} saved histories do not hold" if count > 1 else "A saved history does not hold") + (
            ". While that lasts, inspecting such a collection, reading its history and saves to it that this service makes "
            "itself are refused. Queries still answer, and the save core does not read old history.")
    else:
        summary = "No check of the saved histories has ended yet." if at is None else "Every saved history held at the last check."
    return {
        "summary": summary,
        "last_finished": at,
        "is_overdue": finished is not None and time.time() - finished > OVERDUE_SECONDS,
        "history_damaged": _day(record.get("fault_at")),
        "faults": record.get("faults", []),
        "fault_count": count,
        "last_failure": record.get("failure"),
        "collections": record.get("collections"),
        "longest_read_seconds": record.get("longest_read_seconds"),
    }


# --- its thread ---------------------------------------------------------------------------------

_LOCK = threading.Lock()
_thread: threading.Thread | None = None
#: A stop ends a wait for requests at once (`foreground_priority.StopEvent`).
_stop = foreground_priority.StopEvent()


def start(vault_root: Path) -> threading.Thread:
    """Start the check's thread. Idempotent: a second call returns the live one."""
    global _thread
    with _LOCK:
        if _thread is not None and _thread.is_alive():
            if _stop.is_set():
                raise RuntimeError("the history check is stopping")
            return _thread
        _stop.clear()
        _thread = threading.Thread(target=owner_local_thread(_run), args=(Path(vault_root).resolve(),),
                                   name="exomem-history-check", daemon=True)
        _thread.start()
        return _thread


def stop(timeout: float = 2.0, *, worker: threading.Thread | None = None) -> None:
    """Stop the thread and wait briefly. A running check ends after its present piece and starts over the next time."""
    global _thread
    with _LOCK:
        thread = _thread
        if worker is not None and thread is not worker:
            return
        _stop.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=timeout)
    with _LOCK:
        if _thread is thread and (thread is None or not thread.is_alive()):
            _thread = None


def _run(vault: Path) -> None:
    _stop.wait(START_SECONDS)
    while not _stop.is_set():
        try:
            if not service_standby.in_standby() and due(_record(vault), time.time()):
                check_now(vault, stop=_stop)
        except foreground_priority.BulkCancelled:
            return
        except Exception as error:  # noqa: BLE001 - a check that failed must not end the thread or deny the service
            kind = getattr(error, "sqlite_errorname", None) or type(error).__name__
            log.warning("the histories could not be checked (%s); the next try follows", kind)
            _keep(vault, {**(_record(vault) or {}), "failure": {"at": time.time(), "kind": kind}})
        _stop.wait(POLL_SECONDS)
