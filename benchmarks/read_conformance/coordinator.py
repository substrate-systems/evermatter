"""Store mode for a fixture vault: the shipped lease coordinator on a loopback port, and the capability that makes init enrol a store.

A store-mode vault keeps its pages and rows in `collections.sqlite`, which is what the engine reads. Its
writer holds a lease from a coordinator, so a fixture child starts the shipped coordinator app on a
loopback port, as the product's own store-mode tests do, and ends it with the child. Loads the product.
"""

from __future__ import annotations

import os
import socket
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

BEARER = "lease"
OPERATOR_ENV = "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"
OPERATOR = "operator-credential-scoreboard"
START_BOUND_SECONDS = 10.0
NEVER_SECONDS = 10.0 * 365 * 86400
_IDLE_SECONDS = 0.05
_QUEUES = ("store_derivation_queue", "store_projection_queue", "scope_set_queue", "sensitivity_owed")


def stop_publishing() -> None:
    """Publish no more copies of the store: a copy writes to the store at a time that no save chose.

    Not before the vault is built. A new collection is served only once a copy holds it, and a copy that a busy
    machine makes fail is tried again after the interval that this puts off for good.
    """
    from evermatter.collection_store import runtime

    runtime.PUBLISH_SETTLE_SECONDS = runtime.PUBLISH_INTERVAL_SECONDS = NEVER_SECONDS


def publishing(store: Path) -> bool:
    """Whether a copy of the store is under way. One that is cut off names its folder by inode number, so a copy of the
    vault can neither finish it nor save anything."""
    from evermatter.collection_store import schema

    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)) as conn:
        return conn.execute(
            "SELECT 1 FROM store_meta WHERE key = ?", (schema.META_PENDING_REPLICA_PUBLICATION,)).fetchone() is not None


def _stop_timers() -> None:
    """Put off the full pass that looks for hand edits once a minute, and let the store thread start owed work at once."""
    from evermatter import due_state_queue
    from evermatter.collection_store import edit_back, runtime
    from evermatter.vault_store import projector

    edit_back.FULL_PASS_SECONDS = NEVER_SECONDS
    runtime.IMPORT_IDLE_SECONDS = projector.POLL_SECONDS = due_state_queue.SAVE_INTERVAL_SECONDS = _IDLE_SECONDS


def _views_due(vault: Path, pending: int) -> bool:
    """Whether the store thread still checks the files of the record collections, or waits for one to settle.

    A file that is new to it, as each file of a copied vault is, waits two seconds, in which nothing moves. ``pending``
    views are done once two passes have tried them.
    """
    from evermatter.collection_store import capability, edit_back, runtime

    thread = runtime._SERVERS[vault.resolve()]
    if not capability.views_published(vault):
        return False
    if thread._history_policy is None or thread._view_changes or thread._view_census_needed or thread._views_owed:
        return True
    # The wait for a file is short beside the one for the next full pass, in a process that stopped its timers and in
    # one that did not.
    settles = (thread._edit_back is not None
               and thread._edit_back.wait(time.monotonic()) < edit_back.FULL_PASS_SECONDS / 2)
    return settles or thread._views_after is not None or (pending > 0 and thread._views_passes < 2)


def due_state_work() -> dict[str, int]:
    """In how many vaults a thread of the due-state queue still has something to do.

    No file moves while a thread works out an item or a rebuild, or puts together the payload that it writes. In a large
    vault each of them takes seconds.
    """
    from evermatter import due_state_queue

    queues = tuple(due_state_queue._RUNTIMES.values())
    return {
        "due-state work": sum(queue.done < queue.next_seq or queue.building > 0 or queue.rebuilding or queue._replay_due()
                              for queue in queues),
        # The saver takes the payload out of ``to_save`` before it writes it.
        "due-state save": sum(queue.to_save is not None or (queue.published is not None and queue.saved < queue.taken)
                              for queue in queues),
    }


def owed(store: Path, vault: Path) -> dict[str, int]:
    """What each of the store's queues and passes still has to do; an intent that failed for good is not owed."""
    from evermatter.collection_store import authority
    from evermatter.vault_store import rederive, scope_pass

    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)) as conn:
        work = {
            **due_state_work(),
            "registry pass": int(rederive.pending(conn, vault) != rederive.IDLE),
            # Asked at a time before any retry is due: a row that stays unresolved is no work of an earlier save.
            "scope pass": int(scope_pass.pending(conn, vault, scope_pass.Retry(), now=-1.0) != rederive.IDLE),
            # A collection that the store has not taken in yet: the next save would be refused as if there were none.
            "collection create": int(authority.pending_create(conn) is not None),
            "views pass": int(_views_due(vault, conn.execute(
                "SELECT count(*) FROM projection_state WHERE state='pending'").fetchone()[0])),
        }
        for table in _QUEUES:
            columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
            open_only = " WHERE failed_code IS NULL" if "failed_code" in columns else ""
            work[table] = conn.execute(f'SELECT count(*) FROM "{table}"{open_only}').fetchone()[0]  # noqa: S608
    return {table: count for table, count in work.items() if count}


@contextmanager
def store_mode(work: Path) -> Iterator[str]:
    """Serve a coordinator, point the vault's writer lease at it, and release the default store-mode capability.

    A vault that is opened inside this context has no pass that writes by the clock, and `stop_publishing` ends the
    store's copies once the vault is built.
    """
    import uvicorn

    from evermatter import writer_lease
    from evermatter.collection_store import capability
    from evermatter.lease_coordinator import create_app

    # The default-store capability ships dark, so a fresh init stays file mode unless this process releases it.
    capability.RELEASED = capability.RELEASED | {capability.VAULT_STORE_DEFAULT_V1}
    _stop_timers()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    listener.bind(("127.0.0.1", 0))
    app = create_app(database=work / "coordinator.sqlite", bearer_token=BEARER, operator_token=OPERATOR)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none", lifespan="off", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + START_BOUND_SECONDS
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("the lease coordinator did not start")
        time.sleep(0.01)
    url = f"http://127.0.0.1:{listener.getsockname()[1]}"
    os.environ.update({
        "EVERMATTER_WRITER_LEASE_URL": url, "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "conformance", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": BEARER, "EVERMATTER_WRITER_LEASE_PREFERRED": "1",
        "EVERMATTER_WRITER_LEASE_TTL": "10", OPERATOR_ENV: OPERATOR,
    })
    try:
        yield url
    finally:
        # The writer's lease manager stops before the coordinator it renews against.
        manager = writer_lease._MANAGERS.pop(writer_lease.LeaseConfig.from_env(), None)
        if manager is not None:
            manager.close()
        server.should_exit = True
        thread.join(START_BOUND_SECONDS)
        listener.close()
