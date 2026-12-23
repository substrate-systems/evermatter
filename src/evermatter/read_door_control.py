"""The socket between the worker and its read door: the door's lease one way, the worker's bookkeeping the other.

Only the worker writes the vault's state, so the door asks and tells over this socket (design D12):

- **lease.** The door renews it about once a second and names its oldest open window. The worker answers with
  ``LeaseManager.door_lease``, or none while it serves no admitted store. The connection is the lease: when it ends,
  whichever side ended, the worker ends the lease and the door exits, so no door outlives the worker that let it in.
- **intents.** What a served request leaves to record (its log rows, its ledger row), sent after the reply left. The
  door keeps at most ``QUEUE`` of them and counts what it drops; a lost one loses a log row, never a reply.

One JSON object per line. The door names its release first, and the worker refuses another release's door.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import queue
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__, read_door, read_gate

log = logging.getLogger(__name__)

RENEW_SECONDS = 1.0
QUEUE = 256
#: How long the door waits for the worker's answer to one renewal. The lease it holds expires by itself.
REPLY_SECONDS = 5.0


def _line(message: dict[str, Any]) -> bytes:
    # A call's facts hold sets and tuples, which their reader takes as lists.
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"), default=list).encode("utf-8") + b"\n"


def _send(sock: socket.socket, message: dict[str, Any]) -> None:
    sock.sendall(_line(message))


# -- the worker's side ------------------------------------------------------------------------------------------


def listen(manager: Any, vault_root: Callable[[], Path]) -> threading.Thread | None:
    """Serve this worker's door on the socket the service manager named, or None when it supervises no door.

    Called once this process owns the writer lease. The socket replaces the previous worker's: its door still
    holds a connection to that worker and exits with it.
    """
    path = os.environ.get(read_door.CONTROL_ENV)
    if not path or read_door.in_door():
        return None
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        listener.bind(path)
        os.chmod(path, 0o600)
        listener.listen(4)
    except OSError:
        listener.close()
        log.warning("the read door's control socket could not be opened; this worker lets no door in", exc_info=True)
        return None
    thread = threading.Thread(
        target=_accept, args=(listener, manager, vault_root), name="read-door-control", daemon=True)
    thread.start()
    return thread


def _accept(listener: socket.socket, manager: Any, vault_root: Callable[[], Path]) -> None:
    while True:
        try:
            sock, _ = listener.accept()
        except OSError:
            return
        threading.Thread(
            target=_serve, args=(sock, manager, vault_root), name="read-door-link", daemon=True).start()


def _serve(sock: socket.socket, manager: Any, vault_root: Callable[[], Path]) -> None:
    with sock, sock.makefile("rb") as lines:
        try:
            hello = json.loads(lines.readline() or b"null")
            if not isinstance(hello, dict) or hello.get("release") != __version__:
                _send(sock, {"refused": "release"})
                return
            _send(sock, {"release": __version__})
            if hello.get("link") == "lease":
                _serve_lease(sock, lines, manager)
            else:
                for line in lines:
                    _record(vault_root(), json.loads(line))
        except (OSError, ValueError):
            return  # the door ended; its lease ended with it
        except Exception:  # noqa: BLE001 - a door's link never takes the worker with it
            log.warning("the read door's link failed", exc_info=True)


def _serve_lease(sock: socket.socket, lines: Any, manager: Any) -> None:
    from . import read_engine_client

    held = None
    try:
        for line in lines:
            granted = manager.door_lease(read_door.SLOTS)
            if held is not None:
                held.end()
            held = granted
            if granted is not None:
                granted.report(json.loads(line).get("oldest_window"))
                # The engine starts closed, and one that restarted is closed again.
                read_engine_client.open_store()
            lease = None if granted is None else granted.lease
            _send(sock, {"lease": None if lease is None else [lease.slots, lease.expires, lease.fencing_token]})
    finally:
        if held is not None:
            held.end()


def _record(root: Path, intent: dict[str, Any]) -> None:
    """Record one thing a door-served request left to record, through the function the worker's own read calls."""
    from . import (
        call_ledger,
        command_surface,
        latency_watch,
        query_log,
        runtime_readiness,
        working_set_heat,
    )
    from .governance import principal

    kind = intent.pop("kind", None)
    try:
        # A door serves the owner only, so what it leaves to record is the owner's.
        with (command_surface.mcp_request_correlation(intent.pop("request_id", None) or "unknown"),
              principal.library_scope()):
            if kind == "query_log":
                intent.pop("tool", None)
                query_log.log_get_call(**intent)
            elif kind == "heat":
                client = working_set_heat.client_label(str(intent.get("client") or "").strip().casefold())
                working_set_heat.note_selection(
                    root, intent["paths"], intent["reason"], attribution=working_set_heat.Attribution(client=client))
            elif kind == "call":
                row = intent["row"]
                call_ledger.record_call(**row, facts=intent["facts"])
                latency_watch.observe(**intent["watch"])
                command_surface._log_tool_success(tool=row["tool"], duration_ms=row["duration_ms"])  # noqa: SLF001
                runtime_readiness.get_silent_traffic_monitor().record_successful_tool_call()
    except Exception:  # noqa: BLE001 - a log row never breaks the link that carries the next one
        log.warning("a read door's record was not kept", exc_info=True)


# -- the door's side --------------------------------------------------------------------------------------------


class Link:
    """The door's end: the lease it holds now, and the queue of what its replies left to record."""

    def __init__(self, path: Path, *, oldest_window: Callable[[], float | None]) -> None:
        self._path, self._oldest_window = path, oldest_window
        self._lease_sock = self._connect("lease")
        self._intents_sock = self._connect("intents")
        self._queue: queue.Queue[bytes] = queue.Queue(QUEUE)
        self.lease: read_gate.Lease | None = None
        self.dropped = 0

    def _connect(self, link: str) -> socket.socket:
        """Connect to the worker of this release. Raises ``OSError`` while none listens and ``RuntimeError`` when
        another release's worker does."""
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(REPLY_SECONDS)
            sock.connect(os.fspath(self._path))
            _send(sock, {"link": link, "release": __version__})
            with sock.makefile("rb") as lines:
                answer = json.loads(lines.readline() or b"{}")
        except ValueError as error:
            sock.close()
            raise OSError("the worker sent no answer") from error
        except OSError:
            sock.close()
            raise
        if answer.get("release") != __version__:
            sock.close()
            raise RuntimeError("the worker runs another release")
        return sock

    def start(self, ended: Callable[[], None]) -> None:
        """Renew and send until the worker goes; then call ``ended`` once per link."""
        for name, run in (("read-door-lease", self._renew), ("read-door-intents", self._send_intents)):
            def body(run: Callable[[], None] = run) -> None:
                try:
                    run()
                except (OSError, ValueError):
                    log.info("the worker ended this door's link")
                finally:
                    self.lease = None
                    ended()

            threading.Thread(target=body, name=name, daemon=True).start()

    def _renew(self) -> None:
        with self._lease_sock.makefile("rb") as lines:
            while True:
                _send(self._lease_sock, {"oldest_window": self._oldest_window()})
                granted = json.loads(lines.readline() or b"null")
                if granted is None:
                    raise OSError("the worker closed the lease")
                self.lease = None if granted["lease"] is None else read_gate.Lease(*granted["lease"])
                time.sleep(RENEW_SECONDS)

    def _send_intents(self) -> None:
        self._intents_sock.settimeout(None)
        while True:
            self._intents_sock.sendall(self._queue.get())

    def record(self, intents: list[dict[str, Any]]) -> None:
        """Queue what a served request left to record. Never waits: a full queue drops and counts."""
        for intent in intents:
            try:
                self._queue.put_nowait(_line(intent))
            except (queue.Full, TypeError, ValueError):
                self.dropped += 1
