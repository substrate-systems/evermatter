"""The socket between the worker and its read door: the door's lease one way, the worker's bookkeeping the other.

Only the worker writes the vault's state, so the door asks and tells over this socket (design D10):

- **lease.** The door renews it about once a second and names its oldest open window. The worker answers with
  ``LeaseManager.door_lease``, or none while it serves no admitted store. The connection is the lease: when it ends,
  whichever side ended, the worker ends the lease and the door exits, so no door outlives the worker that let it in.
  A door that leaves between two receipts says goodbye. After any other end, and before it lets the next door in, the
  worker counts the receipt that a killed door may have left half recorded (``receipts.close_exit_gap``).
- **intents.** What a served request leaves to record (its log rows, its ledger row), and the older state that a recall
  was answered from, sent after the reply left. The door keeps at most ``QUEUE`` of them and counts what it drops; a
  lost one loses a log row, never a reply. A door that ends hands over what is left first, for as long as its end may
  take.
- **state.** What a recall reads of the worker's memory, sent before the door needs it (``read_door_state``). Only a door
  that answers recalls opens it. Each lease answer names the number that the door has to hold.
- **marks.** For a shadowed read, the door asks what the worker's own read left to record (``read_door.marks_of``).
- **coordinator.** A records read asks who owns the collection store. The worker holds the credential for that, so it asks
  the lease coordinator at once and states the answer. Each thread of the door that asks opens one.

One JSON object per line, but for the entries of a state message. The door names its release first, and the worker
refuses another release's door.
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
import urllib.error
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from typing import Any

from . import __version__, read_door, read_door_state, read_gate

log = logging.getLogger(__name__)

RENEW_SECONDS = 1.0
#: A renewal that takes longer says in the log which of its steps took the time.
SLOW_SECONDS = 1.0
QUEUE = 256
#: How long the door waits for the worker's answer on a link.
REPLY_SECONDS = 5.0
#: The same for a renewal of the lease. A whole worker can stand still for seconds, and a new door takes longer than that
#: to start. The lease it holds expires by itself meanwhile, and a worker that died closes the link at once.
RENEWAL_SECONDS = 20.0
#: How long a door that leaves waits for room to say so. One that could not is checked as a killed one.
GOODBYE_SECONDS = 0.1
#: The pause after the worker could not let a door in. The connection waits meanwhile, and what was short may be free.
ACCEPT_AGAIN_SECONDS = 0.5


def _line(message: dict[str, Any]) -> bytes:
    # A call's facts hold sets and tuples, which their reader takes as lists.
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"), default=list).encode("utf-8") + b"\n"


def _send(sock: socket.socket, message: dict[str, Any]) -> None:
    sock.sendall(_line(message))


# -- the worker's side ------------------------------------------------------------------------------------------


def listen(manager: Any, vault_root: Callable[[], Path]) -> threading.Thread | None:
    """Serve this worker's door on the socket the service manager named, or None when it supervises no door. Always None
    on Windows, where no door runs, whatever the setting says.

    Called once this process owns the writer lease. The socket replaces the previous worker's: its door still
    holds a connection to that worker and exits with it.
    """
    path = os.environ.get(read_door.CONTROL_ENV)
    if os.name == "nt" or not path or read_door.in_door():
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
        sock = None
        try:
            sock, _ = listener.accept()
            threading.Thread(
                target=_serve, args=(sock, manager, vault_root), name="read-door-link", daemon=True).start()
        except (OSError, RuntimeError):  # no descriptor or no thread is left now; the door asks again
            if sock is not None:
                sock.close()
            if listener.fileno() < 0:
                return
            log.warning("the read door's control socket could not let a door in", exc_info=True)
            time.sleep(ACCEPT_AGAIN_SECONDS)


def _serve(sock: socket.socket, manager: Any, vault_root: Callable[[], Path]) -> None:
    with sock, sock.makefile("rb") as lines:
        try:
            hello = json.loads(lines.readline() or b"null")
            if not isinstance(hello, dict) or hello.get("release") != __version__:
                _send(sock, {"refused": "release"})
                return
            _send(sock, {"release": __version__})
            if hello.get("link") == "lease":
                _serve_lease(sock, lines, manager, vault_root)
            elif hello.get("link") == "state":
                read_door_state.serve(sock, vault_root())
            elif hello.get("link") == "marks":
                for line in lines:
                    _send(sock, {"marks": read_door.marks_of(json.loads(line)["copy"])})
            elif hello.get("link") == "coordinator":
                for _ in lines:
                    _send(sock, _coordinator(manager))
            else:
                for line in lines:
                    _record(vault_root(), json.loads(line))
        except (OSError, ValueError):
            return  # the door ended; its lease ended with it
        except Exception:  # noqa: BLE001 - a door's link never takes the worker with it
            log.warning("the read door's link failed", exc_info=True)


def _coordinator(manager: Any) -> dict[str, Any]:
    """What the lease coordinator states of itself now, or the HTTP status with which it refused this worker."""
    from .cli_ops import OpError

    try:
        return {"status": manager.client.stated()}
    except OpError as error:
        cause = error.__context__
        return {"refused": cause.code if isinstance(cause, urllib.error.HTTPError) else None}


def _count_half_recorded(vault_root: Callable[[], Path]) -> None:
    from .governance import receipts

    try:
        receipts.close_exit_gap(vault_root())
    except Exception:  # noqa: BLE001 - what it could not check stays refused, as before
        log.warning("the receipts were not checked after a read door's end", exc_info=True)


class _Renewal:
    """How long each step of one renewal took. The door's lease runs out while it waits too long for the answer."""

    def __init__(self) -> None:
        self._steps: dict[str, float] = {}
        self._since = time.monotonic()

    def did(self, step: str) -> None:
        now = time.monotonic()
        self._steps[step], self._since = now - self._since, now

    def end(self) -> None:
        if sum(self._steps.values()) > SLOW_SECONDS:
            log.warning("event=read_door_lease_slow %s",
                        " ".join(f"{step}={seconds:.2f}s" for step, seconds in self._steps.items()))


def _serve_lease(sock: socket.socket, lines: Any, manager: Any, vault_root: Callable[[], Path]) -> None:
    from . import read_engine_client

    held, left_well = None, False
    # The door before this one is gone, and it may have ended together with the worker that served it.
    _count_half_recorded(vault_root)
    try:
        for line in lines:
            asked = json.loads(line)
            if asked.get("goodbye"):
                left_well = True
                return
            renewal = _Renewal()
            granted = manager.door_lease(read_door.SLOTS)
            renewal.did("door_lease")
            if held is not None:
                held.end()
            held = granted
            renewal.did("last_lease")
            if granted is not None:
                granted.report(asked.get("oldest_window"))
                renewal.did("report")
                # The engine starts closed, and one that restarted is closed again.
                read_engine_client.open_store()
                renewal.did("open_store")
            renewal.end()
            lease = None if granted is None else granted.lease
            _send(sock, {"lease": None if lease is None else [lease.slots, lease.expires, lease.fencing_token],
                         "state": read_door_state.newest()})
    finally:
        if held is not None:
            held.end()
        if not left_well:
            _count_half_recorded(vault_root)


def record_cell_read(root: Path, intents: list[dict[str, Any]]) -> None:
    """Keep the caller's identity and correlation in the worker after a cell read."""
    for intent in intents:
        _record(root, intent, in_worker=True)


def _record(root: Path, intent: dict[str, Any], *, in_worker: bool = False) -> None:
    """Record one thing a door-served request left to record, through the function the worker's own read calls."""
    from . import (
        call_ledger,
        command_surface,
        latency_watch,
        local_ingress,
        query_log,
        runtime_readiness,
        served_context,
        server_rest,
        working_set_heat,
        working_set_runtime,
    )
    from .governance import principal

    kind, client = intent.pop("kind", None), intent.pop("client", None)
    try:
        # Only the separate door needs to restore the owner's context.
        request_id = intent.pop("request_id", None) or "unknown"
        with (contextlib.nullcontext() if in_worker else command_surface.mcp_request_correlation(request_id),
              contextlib.nullcontext() if in_worker else principal.library_scope()):
            if kind == "query_log":
                # A page read and a recall name their tool; a search is the other row that this log keeps.
                tool = intent.pop("tool", None)
                if tool is None:
                    query_log.log_search(**intent)
                elif tool == read_door.RECALL:
                    query_log.keep_activation(**intent)
                else:
                    query_log.log_get_call(**intent)
            elif kind == "served_context":
                served_context.record(root, **intent, timeout=served_context.DOOR_INSERT_TIMEOUT_SECONDS)
            elif kind == "transit":
                local_ingress.log_owner_credential(intent["credential"])
            elif kind == "recalled":
                read_door_state.recalled(intent)
            elif kind == "lagging":
                working_set_runtime.follow_lag(root, **intent)
            elif kind == "heat":
                label = working_set_heat.client_label(str(client or "").strip().casefold())
                working_set_heat.note_selection(
                    root, intent["paths"], intent["reason"], attribution=working_set_heat.Attribution(client=label))
            elif kind == "call":
                row = intent["row"]
                call_ledger.record_call(**row, facts=intent["facts"])
                latency_watch.observe(**intent["watch"])
                if intent["watch"]["surface"] == "rest":
                    server_rest._log_rest_success(tool=row["tool"], duration_ms=round(row["duration_ms"], 2))  # noqa: SLF001
                    return
                command_surface._log_tool_success(tool=row["tool"], duration_ms=row["duration_ms"])  # noqa: SLF001
                runtime_readiness.get_silent_traffic_monitor().record_successful_tool_call()
    except Exception:  # noqa: BLE001 - a log row never breaks the link that carries the next one
        log.warning("a read door's record was not kept", exc_info=True)


# -- the door's side --------------------------------------------------------------------------------------------


class Link:
    """The door's end: the lease it holds now, and the queue of what its replies left to record."""

    #: Whether the worker takes no more records of this door.
    _cut = False

    def __init__(self, path: Path, *, oldest_window: Callable[[], float | None]) -> None:
        self._path, self._oldest_window = path, oldest_window
        self._lease_sock = self._connect("lease")
        self._intents_sock = self._connect("intents")
        self._marks_sock = self._connect("marks")
        #: Only a door that serves recalls costs the worker this.
        self._state_sock = self._connect("state") if any(
            read_door.command_of(name) == read_door.RECALL for name in read_door.commands_in("on", "shadow")) else None
        #: None once a question went unanswered.
        self._marks_lines: Any = self._marks_sock.makefile("rb")
        self._marks_lock = threading.Lock()
        #: Each thread that asks for the coordinator's status has a link of its own, so that no read waits for another's.
        self._asks = threading.local()
        self._queue: queue.Queue[bytes] = queue.Queue(QUEUE)
        self.lease: read_gate.Lease | None = None
        #: The number of the recall state that the worker named last, and when that is too old (``state``).
        self._state: tuple[int | None, float] = (None, 0.0)
        self.dropped = 0

    @property
    def state(self) -> int | None:
        """The number of the recall state that the worker named last. None while it names none, and while its next answer
        is late: what the door holds may be old by then."""
        number, until = self._state
        return number if time.monotonic() < until else None

    def _connect(self, link: str) -> socket.socket:
        """Connect to the worker of this release. Raises ``OSError`` while none listens and ``RuntimeError`` when
        another release's worker does."""
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(REPLY_SECONDS)
            sock.connect(os.fspath(self._path))
            _send(sock, {"link": link, "release": __version__})
            # Unbuffered: a buffer would keep what the worker sends right after its answer, as it does on ``state``.
            with sock.makefile("rb", buffering=0) as lines:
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

    def start(self, ended: Callable[[int], None]) -> None:
        """Renew and send until the worker goes; then call ``ended`` once per link, with the status to exit with."""
        links = [("read-door-lease", self._renew), ("read-door-intents", self._send_intents)]
        if self._state_sock is not None:
            links.append(("read-door-state", self._follow_state))
        for name, run in links:
            def body(run: Callable[[], None] = run) -> None:
                status = 0
                try:
                    run()
                except TimeoutError:
                    log.warning("the worker took more than %.0f s to renew this door's lease", RENEWAL_SECONDS)
                    status = read_door.WORKER_SLOW
                except (OSError, ValueError):
                    log.info("the worker ended this door's link")
                finally:
                    self.lease = None
                    ended(status)

            threading.Thread(target=body, name=name, daemon=True).start()

    def _renew(self) -> None:
        self._lease_sock.settimeout(RENEWAL_SECONDS)
        with self._lease_sock.makefile("rb") as lines:
            while True:
                _send(self._lease_sock, {"oldest_window": self._oldest_window()})
                granted = json.loads(lines.readline() or b"null")
                if granted is None:
                    raise OSError("the worker closed the lease")
                self._state = granted["state"], time.monotonic() + RENEW_SECONDS + REPLY_SECONDS
                self.lease = None if granted["lease"] is None else read_gate.Lease(*granted["lease"])
                time.sleep(RENEW_SECONDS)

    def goodbye(self) -> None:
        """Tell the worker that no receipt of this door is half recorded. The caller holds the receipt lock and exits."""
        with contextlib.suppress(OSError):
            self._lease_sock.settimeout(GOODBYE_SECONDS)
            _send(self._lease_sock, {"goodbye": True})

    def _send_intents(self) -> None:
        self._intents_sock.settimeout(None)
        try:
            while True:
                self._intents_sock.sendall(self._queue.get())
                self._queue.task_done()
        finally:
            self._cut = True

    def handed_over(self) -> bool:
        """Whether nothing is left to send: the worker has every record, or takes none any more."""
        return self._cut or not self._queue.unfinished_tasks

    def _follow_state(self) -> None:
        assert self._state_sock is not None
        self._state_sock.settimeout(None)
        read_door_state.follow(self._state_sock)

    def marks(self, copy: str) -> list[str] | None:
        """What the worker's own read of a shadowed request left to record, or None when the worker cannot say."""
        with self._marks_lock:
            try:
                if self._marks_lines is None:
                    self._marks_sock = self._connect("marks")
                    self._marks_lines = self._marks_sock.makefile("rb")
                _send(self._marks_sock, {"copy": copy})
                line = self._marks_lines.readline()
                if not line:
                    raise OSError("the worker closed the marks")
                return json.loads(line)["marks"]
            except (OSError, ValueError, RuntimeError):
                # The answer to this question may still come, so the next one is asked over a new connection.
                self._marks_lines = None
                self._marks_sock.close()
                return None

    def coordinator(self, seconds: float) -> dict[str, Any]:
        """The lease coordinator's status, which the worker asks for with its credential now (``coordinator_status``)."""
        end = time.monotonic() + seconds
        for kept in (True, False):  # the worker may have closed a link that was idle, so a new one asks once more
            sock = getattr(self._asks, "sock", None) if kept else None
            if sock is None:
                if kept:
                    continue
                sock = self._asks.sock = self._connect("coordinator")
            try:
                sock.settimeout(max(0.001, end - time.monotonic()))
                _send(sock, {"ask": "status"})
                with sock.makefile("rb", buffering=0) as lines:
                    line = lines.readline()
                if not line:
                    raise ConnectionResetError("the worker closed the link")
                answer = json.loads(line)
            except (OSError, ValueError) as error:
                # The answer to this question may still come, so the next one is asked over a new link.
                self._asks.sock = None
                sock.close()
                if kept and isinstance(error, ConnectionError):
                    continue
                raise OSError("the worker did not state the coordinator's status") from error
            if "status" in answer:
                return answer["status"]
            if answer["refused"] is None:
                raise OSError("the lease coordinator did not answer the worker")
            raise urllib.error.HTTPError("", answer["refused"], "the lease coordinator refused the worker", Message(), None)
        raise OSError("the worker did not state the coordinator's status")

    def record(self, intents: list[dict[str, Any]]) -> None:
        """Queue what a served request left to record. Never waits: a full queue drops and counts."""
        for intent in intents:
            try:
                self._queue.put_nowait(_line(intent))
            except (queue.Full, TypeError, ValueError):
                self.dropped += 1
