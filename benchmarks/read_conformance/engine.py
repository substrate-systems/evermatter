"""The Rust read engine, started as the supervisor starts it and asked through the worker's own client.

The engine reads the collection store through a window that the worker grants. This module pins that
window on the fixture's store, asks one case at a time and reports the engine's reply and its revision.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evermatter import read_engine_client
from evermatter.collection_store import connection, schema, views

OWNER = {"kind": "owner", "is_owner": True, "hash": "owner"}
# The engine serves the owner principal only, first. A case names its principal so a later class can join.
PRINCIPALS = {"owner": OWNER}
BUDGET_MS = 5000
GUARD_RESERVE_MS = 100
GRANT_EPOCH = 1
START_BOUND_SECONDS = 10.0
STOP_BOUND_SECONDS = 5.0
MEMORY_GRANT_BYTES = 64 << 20


def revision(store: Path) -> int | None:
    """The store's commit sequence, which is the revision the engine pins; None before the store exists."""
    if not store.exists():
        return None
    link = sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)
    try:
        row = link.execute("SELECT value FROM store_meta WHERE key = ?", (schema.META_COMMIT_SEQ,)).fetchone()
    finally:
        link.close()
    return None if row is None else int(row[0])


def derivation_pending(store: Path) -> bool:
    """Whether the store still owes derived rows for a committed write; an intent that failed is not owed."""
    link = sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)
    try:
        return link.execute("SELECT 1 FROM store_derivation_queue WHERE failed_code IS NULL LIMIT 1").fetchone() is not None
    finally:
        link.close()


def pin(store: Path) -> dict[str, Any]:
    """The frame's ``store``: which store, at which grant, with which file."""
    link = sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)
    try:
        identity = views.store_identity(link)
    finally:
        link.close()
    return {
        "root": str(store.parent), "store_id": identity["store_id"], "instance_id": identity["instance_id"],
        "epoch": GRANT_EPOCH, "files": {connection.STORE_FILENAME: read_engine_client.file_identity(store)},
    }


@dataclass(frozen=True)
class Answer:
    """What the engine said to one case."""

    status: str
    reason: str | None
    reply: Any
    records: list[dict[str, Any]]
    intents: list[Any]
    revision: int | None
    timings: dict[str, float]

    def wire(self) -> dict[str, Any]:
        return {"status": self.status, "reason": self.reason, "reply": self.reply, "records": self.records,
                "intents": self.intents, "revision": self.revision, "timings": self.timings}


class Engine:
    """One engine process with its window open on one store. Use as a context manager."""

    def __init__(self, binary: Path, store: Path) -> None:
        self._binary = binary
        self._store = store
        self._runtime = Path(tempfile.mkdtemp(prefix="re-"))  # a Unix socket path is length-limited
        self._process: subprocess.Popen[bytes] | None = None
        self._client: read_engine_client.ReadEngineClient | None = None

    def __enter__(self) -> Engine:
        socket_path = self._runtime / read_engine_client.SOCKET_NAME
        self._process = subprocess.Popen(
            [str(self._binary), "--socket", str(socket_path), "--memory-grant-bytes", str(MEMORY_GRANT_BYTES),
             "--watch-stdin"],
            stdin=subprocess.PIPE,
        )
        deadline = time.monotonic() + START_BOUND_SECONDS
        while not socket_path.exists():
            if self._process.poll() is not None or time.monotonic() > deadline:
                self.__exit__(None, None, None)
                raise RuntimeError("the read engine did not start")
            time.sleep(0.01)
        self._client = read_engine_client.ReadEngineClient(socket_path)
        self._client.reopen_store(GRANT_EPOCH)
        return self

    def ask(self, op: str, args: dict[str, Any], principal: str = "owner") -> Answer:
        assert self._client is not None
        reply = self._client.request(
            op, args, principal=PRINCIPALS[principal], budget_ms=BUDGET_MS, guard_reserve_ms=GUARD_RESERVE_MS,
            store=pin(self._store),
        )
        return Answer(reply.status, reply.reason, reply.reply, reply.records, reply.intents, reply.revision,
                      reply.timings)

    def __exit__(self, *exc: object) -> None:
        # The engine ends with its stdin; one that ignores that is killed so no process outlives the run.
        try:
            if self._client is not None:
                self._client.close_store(GRANT_EPOCH)
        finally:
            if self._process is not None:
                if self._process.stdin is not None:
                    self._process.stdin.close()
                try:
                    self._process.wait(timeout=STOP_BOUND_SECONDS)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    self._process.wait(timeout=STOP_BOUND_SECONDS)
            shutil.rmtree(self._runtime, ignore_errors=True)
