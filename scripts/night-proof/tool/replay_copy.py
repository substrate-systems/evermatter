"""Private replay adaptations for the shipped processes. The release's judge and replies stay intact."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from evermatter import (
    _held_fs_posix, read_door, read_door_control, read_door_ingress, read_door_serve,
    read_door_supervisor, read_engine_client, read_engine_supervisor, recall_migration, semantic_contract, state_paths,
    warmup,
)
from evermatter.collection_store import admission, derived_rows, runtime
from evermatter.vault_store import derivation
from evermatter.writer_lease import LeaseManager

from bring_up import bring_up, unhurried
from diagnostics import milestone
from evidence import HEADER, TOKEN, label, write

COPY_SECONDS = 90
SETTLE_SECONDS = 120
PROBE_TIMEOUT = 5
PROBE_FAILURES = 12
CONTROL_SECONDS = 45
RENEWAL_SECONDS = 60
NEVER = 86400.0
LINKS = Path(os.environ.get("NIGHT27_LINKS", "/srv/links"))


class _Connection(sqlite3.Connection):
    def execute(self, sql, *args):
        if sql == f"PRAGMA user_version={derived_rows.LAYOUT}":
            assert super().execute("PRAGMA user_version").fetchone() == (derived_rows.LAYOUT,)
            return super().execute("SELECT 1 WHERE 0")
        return super().execute(sql, *args)


def _connect(*args, **options):
    return sqlite3.connect(*args, **{"factory": _Connection, **options})


def _owe_nothing(server):
    if derivation.owed(server.root):
        derivation.owe_after_failure(server.root, time.monotonic() + NEVER)


def _open_store(server, root):
    """The first queued owner read alone can yield during store takeover. Wake the writer explicitly."""
    from evermatter import structured_collections
    from evermatter.governance import principal

    store = state_paths.vault_state_dir(root) / "collections.sqlite"
    milestone("store", "opening")
    while True:
        try:
            if not (server.runtime and server.runtime.door_state()):
                server.call(lambda: None, wake_maintenance=False)
            with principal.owner_local_producer(root, "working_set_index"):
                found = runtime.read_served(root, lambda: structured_collections.discover_collections(root), queue=True)
            with contextlib.closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as rows:
                known = {name for (name,) in rows.execute("SELECT collection_id FROM collections")}
            count = len(known & {collection.collection_id for collection in found})
            milestone("store", "collections", f"{count}/{len(known)}")
            if count == len(known) and server.runtime and server.runtime.door_state():
                break
        except Exception as error:
            milestone("store", "waiting", label(getattr(error, "code", None)) or type(error).__name__)
        time.sleep(1)
    if os.environ.get("NIGHT27_MODEL") == "1":
        bring_up(root)


def _started(server, root, manager, *, start=runtime.StoreServer.__init__):
    start(server, root, manager)
    threading.Thread(target=_open_store, args=(server, root), daemon=True).start()


def _limits():
    # Keep the release's caller budgets. Only the harness's copies, private probes and links wait longer.
    # The first publish is done offline. Give a re-admission some room if the head moved during an interrupted piece.
    if admission.PUBLICATION_SECONDS == 30:
        admission.PUBLICATION_SECONDS = 150.0
    read_door.COPY_MS = COPY_SECONDS * 1000
    # The shipped _Places reserves one slot. Two simultaneous shadow reads need three places total.
    read_door.SLOTS = 3
    read_door_serve._places = read_door_serve._Places(read_door.SLOTS)
    read_door.SETTLE_SECONDS = SETTLE_SECONDS
    # LISTING_READS is bound into _list_folders at import. Setting the constant alone would do nothing.
    read_door_serve._list_folders.__kwdefaults__["reads"] = 1
    read_door_ingress.MAP_PAUSE = 0
    read_door_control.REPLY_SECONDS = CONTROL_SECONDS
    read_door_control.RENEWAL_SECONDS = RENEWAL_SECONDS
    read_engine_supervisor.PROBE_FAILURES = PROBE_FAILURES
    read_engine_supervisor.ReadEngineSupervisor.__init__.__kwdefaults__["ready_seconds"] = 180.0
    read_engine_client.ReadEngineClient.__init__.__kwdefaults__["connect_timeout"] = PROBE_TIMEOUT
    read_engine_client.probe.__defaults__ = (PROBE_TIMEOUT,)
    # A grant acknowledgement is independent of request and handshake waits. Leave close/kill's bound intact.
    def grant(self, epoch):
        with self._grant_lock:
            self._epoch = epoch
            self._control({"op": "reopen", "id": "grant", "epoch": epoch}, PROBE_TIMEOUT)

    read_engine_client.ReadEngineClient.reopen_store = grant

    def engine_probe(self):
        return read_engine_client.probe(self.socket_path, PROBE_TIMEOUT)

    read_engine_supervisor.ReadEngineSupervisor._probe = engine_probe
    # The door probe embeds its timeout in _probe; the supervisor's probe_seconds is only the polling cadence.
    connect = read_door_supervisor._UnixConnection.__init__

    def door_connection(self, path, timeout):
        connect(self, path, max(timeout, PROBE_TIMEOUT))

    read_door_supervisor._UnixConnection.__init__ = door_connection
    unhurried(COPY_SECONDS * 2)


def _observed(connect=read_door_control.Link._connect, send=read_door_control._send, prime=read_door_serve.prime):
    def link(self, name):
        milestone(f"link_{name}", "connecting")
        try:
            result = connect(self, name)
        except OSError as error:
            milestone(f"link_{name}", "retrying", type(error).__name__)
            raise
        milestone(f"link_{name}", "connected")
        return result

    def renewed(sock, message):
        send(sock, message)
        if "lease" in message:
            milestone("lease", "granted" if message["lease"] else "no_grant")

    def warm():
        milestone("warm", "rehearsing")
        try:
            result = prime()
        except read_door_serve.Pass as error:
            milestone("warm", "waiting", label(error.reason))
            raise
        except Exception as error:
            milestone("warm", "failed", type(error).__name__)
            raise
        milestone("warm", "rehearsed", label(result))
        return result

    read_door_control.Link._connect = link
    read_door_control._send = renewed
    read_door_serve.prime = warm
    acquire = LeaseManager.door_lease

    def door_lease(self, slots):
        held = acquire(self, slots)
        if held is None:
            runtime = self._collection_store
            if runtime is None:
                cause = "NoCollectionRuntime"
            elif runtime.door_state() is None:
                if self._fencing_token is None:
                    cause = "NoFencingToken"
                elif self._store_released or self._store_closed:
                    cause = "StoreClosed"
                elif runtime._identity is None:
                    cause = "StoreIdentityPending"
                else:
                    pending = runtime._takeover
                    code = label(pending.code) if pending else None
                    if pending and "deadline" in (pending.reason or ""):
                        code = "PublicationDeadlineElapsed"
                    cause = code or "StoreAdmissionPending"
            elif self.config.enabled and not self._grant_fresh():
                cause = "WriterGrantStale"
            else:
                cause = "ReaderGateUnavailable"
            milestone("grant", "waiting", cause)
        else:
            milestone("grant", "ready")
        return held

    LeaseManager.door_lease = door_lease
    publish = admission._publish_current_epoch

    def publishing(*args, **kwargs):
        milestone("replica", "publishing")
        result = publish(*args, **kwargs)
        outcome = "PublicationDeadlineElapsed" if "deadline" in (result.reason or "") else label(result.status)
        milestone("replica", "complete", outcome)
        return result

    admission._publish_current_epoch = publishing


def _correlate(start=read_door_ingress.DoorUpstream._start, make_copy=read_door_ingress.DoorUpstream.copy):
    def key(headers):
        return next((value.decode("ascii") for name, value in headers
                     if name.lower() == HEADER and TOKEN.fullmatch(value)), None)

    def tracked(self, copy, scope, target, headers, ask_worker):
        attempt = key(headers)
        if attempt:
            file = LINKS / f"{attempt}.json"
            write(file, {"copy": copy.id, "done": False})
        task = start(self, copy, scope, target, headers, ask_worker)
        if attempt:
            def completed(ended):
                fault = ended.cancelled() or ended.exception() is not None
                write(file, {"copy": copy.id, "done": True, "reason": "ComparisonTaskEnded" if fault else None})

            task.add_done_callback(completed)
        return task

    def copied(self, scope, target, headers, body, ask_worker):
        copy = make_copy(self, scope, target, headers, body, ask_worker)
        if (attempt := key(headers)) and (copy is None or copy.unseen):
            write(LINKS / f"{attempt}.json", {"done": True, "reason": label(copy.unseen) if copy else "RouteNotOffered"})
        return copy

    read_door_ingress.DoorUpstream._start = tracked
    read_door_ingress.DoorUpstream.copy = copied


def install():
    _limits()
    _observed()
    _correlate()
    recall_migration.coverage_unchecked = lambda _root: False
    semantic_contract.warm_writer_enrichment = lambda _root: None
    warmup.prime_writer_resolver = lambda _root: None
    _held_fs_posix._OPENAT2_RESOLVE &= ~_held_fs_posix.RESOLVE_NO_XDEV
    derived_rows.sqlite3 = SimpleNamespace(**{**vars(sqlite3), "connect": _connect})
    steps = [name for name in vars(runtime.StoreServer) if name.startswith("_") and name.endswith("_tick") and name != "_next_tick"]
    assert "_registry_tick" in steps
    for name in steps:
        setattr(runtime.StoreServer, name, lambda self, **_: NEVER)
    runtime.StoreServer._derive_owed = _owe_nothing
    runtime.StoreServer.__init__ = _started


# site.py can swallow import failures. The manager, worker and door explicitly verify this token at entry.
install()
INSTALLED = True
