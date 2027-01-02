"""Talk to the read engine, ``evermatter-read``, over its Unix domain socket.

The engine is a separate process that the service manager supervises (``read_engine_supervisor``). This module
owns the worker's side of the wire: the socket, the versioned handshake, the timeouts and the fallback. Every
failure is a reply that says Python serves, with a reason; nothing here raises into a request.

A frame is a 4-byte big-endian length, then one UTF-8 JSON object. The engine's side is
``native/read-engine/src/protocol.rs``; the integration test runs the two together.
"""

from __future__ import annotations

import datetime as dt
import functools
import itertools
import json
import logging
import os
import secrets
import signal
import socket
import struct
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from .page_fields import SHIPPED_LIFE_DATE_FIELDS

if TYPE_CHECKING:
    from .collection_store.ownership import Proof
    from .governance import artifact_census
    from .structured_collections import CollectionManifest, UnreadableManifest

#: ``off``, ``shadow`` or ``on``. No value is off, and a local service sets one when it starts where its owner set none
#: (`read_engine_defaults`). Any other value is off, and status names it.
SWITCH_ENV = "EVERMATTER_READ_ENGINE"
#: The engine's socket. Only the service manager sets it, and only while it supervises an engine.
SOCKET_ENV = "EVERMATTER_READ_ENGINE_SOCKET"
_SWITCH_MODES = frozenset({"off", "shadow", "on"})  # nosemgrep: ep-word-set -- the setting's own closed set of values
BINARY_NAME = "evermatter-read"
#: The file in an engine's folder that says why the installer left the engine out (``read_engine_install``).
ABSENCE_NOTE = "absent"
SOCKET_NAME = "read-engine.sock"
#: Must equal the engine's ``PROTOCOL_VERSION``; a mismatch is refused at the handshake.
PROTOCOL_VERSION = 1
#: How long past the request's own budget the client waits before it gives the request up.
HARD_BOUND_MS = 1000
#: How long before its budget ends the engine stops reading (`REPLY_GRACE_MS` in ``native/read-engine/src/engine.rs``).
REPLY_GRACE_MS = 500
#: How long ``close_store`` waits for the engine's acknowledgement before it kills the engine.
CLOSE_BOUND_SECONDS = 2.0
MAX_REPLY_BYTES = 64 << 20
_HEADER = struct.Struct(">I")

log = logging.getLogger(__name__)


class EngineFailure(Exception):
    """The engine could not answer; ``reason`` is the fallback reason the client counts.

    ``engine`` is the (pid, start time) of the process listening on the socket when one accepted the
    connection but did not answer, so a close that gets no acknowledgement still knows what to kill.
    """

    def __init__(self, reason: str, engine: tuple[int, int | None] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.engine = engine


@dataclass(frozen=True)
class Availability:
    """Whether this process may use an engine at all. ``state`` is None when it may."""

    state: str | None
    reason: str | None = None

    def status(self) -> dict[str, Any]:
        said = "not available on this platform" if self.reason == "platform" else self.reason
        return {"state": self.state, "reason": self.reason, "summary": f"engine {self.state}: {said}"}


@dataclass(frozen=True)
class EngineReply:
    """One request's outcome. ``served`` is True only for a reply the engine served in time."""

    status: str
    reason: str | None
    reply: Any = None
    records: list[dict[str, Any]] = field(default_factory=list)
    intents: list[Any] = field(default_factory=list)
    revision: int | None = None
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def served(self) -> bool:
        return self.status == "served"


def _fallback(reason: str) -> EngineReply:
    return EngineReply(status="fallback", reason=reason)


def switch(environ: Any = None) -> str:
    """The switch's value, or ``invalid``, which keeps the engine off."""
    value = str((os.environ if environ is None else environ).get(SWITCH_ENV, "")).strip().lower() or "off"
    return value if value in _SWITCH_MODES else "invalid"


def engine_binary(python: str | os.PathLike[str] | None = None, version: str | None = None) -> Path:
    """Where the engine of a release goes: a folder of its own in the directory of that release, named after its version.

    The service imports nothing from that folder and runs only this binary of it. An upgrade in place looks for another
    folder, so no release finds the engine of the one before. The interpreter path is not resolved: a virtual
    environment's ``python`` links to the base interpreter, whose directory is not the release's.
    """
    from . import __version__

    directory = Path(python).parent.parent if python else Path(sys.prefix)
    return directory / f"read-engine-{version or __version__}" / "bin" / BINARY_NAME


def absence(binary: Path) -> str:
    """Why a release has no engine: the installer's reason, or ``not_installed`` when it left none."""
    try:
        noted = (binary.parents[1] / ABSENCE_NOTE).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        noted = ""
    return noted if noted.isidentifier() else "not_installed"


def availability(*, environ: Any = None, python: str | os.PathLike[str] | None = None, version: str | None = None,
                 policy: Any = None) -> Availability:
    """Decide, without starting anything, whether an engine runs here and why not."""
    if not sys.platform.startswith("linux"):  # no other platform has a build
        return Availability("absent", "platform")
    binary = engine_binary(python, version)
    if not os.access(binary, os.X_OK):
        return Availability("absent", absence(binary))
    return permission(environ=environ, policy=policy)


def permission(*, environ: Any = None, policy: Any = None) -> Availability:
    """Whether the service's owner lets an engine run, apart from whether a release has one."""
    mode = switch(environ)
    if mode != "shadow" and mode != "on":
        return Availability("off", "switch" if mode == "off" else "switch_invalid")
    if policy is None:
        from . import runtime_resources

        policy = runtime_resources.resolve_policy()
    if policy.read_engine_memory_bytes is None:
        return Availability("off", "no_memory_grant")
    return Availability(None)


def awaited() -> bool:
    """Whether the manager of this worker waits for an engine that the worker's release does not have."""
    return bool(os.environ.get(SOCKET_ENV)) and availability().state == "absent"


def file_identity(path: str | os.PathLike[str]) -> str:
    """The token a frame pins a store file with. A file replaced by rename gets a new one."""
    info = os.stat(path)
    return f"{info.st_dev}:{info.st_ino}"


def _encoded(frame: dict[str, Any]) -> bytes:
    """Raises ``ValueError`` or ``TypeError`` for a frame that no JSON text holds, such as one with half a character."""
    return json.dumps(frame, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _send(sock: socket.socket, body: bytes) -> None:
    sock.sendall(_HEADER.pack(len(body)) + body)


def _receive_exactly(sock: socket.socket, size: int, deadline: float) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise EngineFailure("engine_timeout")
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(min(size - len(chunks), 1 << 20))
        except TimeoutError as error:
            raise EngineFailure("engine_timeout") from error
        except OSError as error:
            raise EngineFailure("engine_exit") from error
        if not chunk:
            raise EngineFailure("engine_exit")
        chunks += chunk
    return bytes(chunks)


def _receive(sock: socket.socket, deadline: float) -> dict[str, Any]:
    (length,) = _HEADER.unpack(_receive_exactly(sock, _HEADER.size, deadline))
    if length > MAX_REPLY_BYTES:
        raise EngineFailure("engine_protocol")
    try:
        frame = json.loads(_receive_exactly(sock, length, deadline))
    except (UnicodeDecodeError, ValueError) as error:
        raise EngineFailure("engine_protocol") from error
    if not isinstance(frame, dict):
        raise EngineFailure("engine_protocol")
    return frame


def _peer_pid(sock: socket.socket, announced: Any) -> int | None:
    """The engine's pid as the kernel reports it, where it does; else the pid its hello announced."""
    if hasattr(socket, "SO_PEERCRED"):
        credentials = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, _uid, _gid = struct.unpack("3i", credentials)
        return pid if pid > 0 else None
    return announced if type(announced) is int and announced > 0 else None


def _process_start(pid: int) -> int | None:
    """A live process's start time, which tells it apart from a later process given the same pid.

    A zombie counts as gone: it has already closed every file it held.
    """
    try:
        tail = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
    except OSError:
        return None
    # Field 3 is the state and field 22 the start time; the process name may itself hold a parenthesis.
    if len(tail) < 20 or tail[0] in {b"Z", b"X"}:  # nosemgrep: ep-word-membership, ep-lexical-intent -- the kernel's exited states
        return None
    return int(tail[19])


class _Connection:
    """One handshaken connection. It carries one request at a time and is closed after any failure."""

    def __init__(self, sock: socket.socket, hello: dict[str, Any]):
        self.sock = sock
        self.hello = hello
        engine = hello.get("engine") if isinstance(hello.get("engine"), dict) else {}
        self.pid = _peer_pid(sock, engine.get("pid"))
        self.started = _process_start(self.pid) if self.pid else None
        self.release = engine.get("version")

    def call(
        self, frame: dict[str, Any], deadline: float, answer: Callable[[str, Any], Any] | None = None, *,
        body: bytes | None = None,
    ) -> dict[str, Any]:
        """Send one request and return its reply. ``answer`` answers what the engine asks before that.

        A caller that must know what was sent gives the encoded ``frame`` as ``body``.
        """
        said: dict[str, Any] | bytes = frame if body is None else body
        while True:
            try:
                # The last receive left its own limit on the socket.
                self.sock.settimeout(max(0.001, deadline - time.monotonic()))
                _send(self.sock, said if isinstance(said, bytes) else _encoded(said))
            except TimeoutError as error:
                raise EngineFailure("engine_timeout") from error
            except OSError as error:
                raise EngineFailure("engine_exit") from error
            except UnicodeEncodeError as error:
                # Half of a surrogate pair in a text: JSON can name it and UTF-8 cannot carry it. Nothing was sent.
                raise EngineFailure("bad_frame") from error
            reply = _receive(self.sock, deadline)
            if reply.get("id") is None and reply.get("reason") == "bad_frame":
                raise EngineFailure("bad_frame")
            if reply.get("id") != frame.get("id"):
                raise EngineFailure("engine_protocol")
            if answer is None or reply.get("op") != "ask":
                return reply
            started = time.monotonic()
            try:
                told = answer(str(reply.get("ask")), reply.get("about"))
            except Exception:  # noqa: BLE001 -- an empty answer says that nobody could look, and the engine refuses
                log.warning("the read engine's question had no answer", exc_info=True)
                told = None
            said = {"id": frame["id"], "op": "answer", "answer": told,
                    "worked_ms": (time.monotonic() - started) * 1000}

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def _connect(path: Path, deadline: float) -> _Connection:
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError as error:  # this process has no descriptor left
        raise EngineFailure("engine_unavailable") from error
    try:
        sock.settimeout(max(0.001, deadline - time.monotonic()))
        try:
            sock.connect(os.fspath(path))
        except OSError as error:
            # Refused, missing or timed out; a close that needs proof asks _listening which one it was.
            raise EngineFailure("engine_unavailable") from error
        hello = {"op": "hello", "id": "hello", "v": PROTOCOL_VERSION}
        try:
            _send(sock, _encoded(hello))
            answer = _receive(sock, deadline)
        except EngineFailure as failure:
            # A stopped or hung engine still accepts into its backlog; the kernel names the listener.
            pid = _peer_pid(sock, None)
            failure.engine = (pid, _process_start(pid)) if pid else None
            raise
        except OSError as error:
            raise EngineFailure("engine_exit") from error
        if answer.get("reason") == "version_mismatch" or answer.get("v") != PROTOCOL_VERSION:
            raise EngineFailure("version_mismatch")
        if answer.get("status") != "ok":
            raise EngineFailure("engine_protocol")
        return _Connection(sock, answer)
    except BaseException:
        sock.close()
        raise


def _listening(path: Path) -> bool:
    """Whether a process may listen on the socket. Only a refused or missing socket proves that none does."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        try:
            sock.connect(os.fspath(path))
        except (ConnectionRefusedError, FileNotFoundError):
            return False
        except OSError:
            return True
    return True


def probe(path: str | os.PathLike[str], timeout: float = 1.0, *, release: str | None = None) -> dict[str, Any]:
    """Handshake and read the engine's status on a fresh connection. Raises ``EngineFailure``."""
    deadline = time.monotonic() + timeout
    connection = _connect(Path(path), deadline)
    try:
        if release is not None and connection.release != release:
            raise EngineFailure("engine_version")
        answer = connection.call({"op": "status", "id": "status"}, deadline)
        return {**answer, "pid": connection.pid}
    finally:
        connection.close()


class ReadEngineClient:
    """The worker's connections to one engine socket, with the store grant it reconciles on each handshake.

    The engine starts with its store closed. The worker grants an epoch with ``reopen_store`` and withdraws it
    with ``close_store``; every new connection first brings the engine to the current grant, so an engine that
    restarted, or one an earlier worker left open, never reads outside a grant this worker holds.
    """

    def __init__(
        self,
        socket_path: str | os.PathLike[str],
        *,
        hard_bound_ms: int = HARD_BOUND_MS,
        connect_timeout: float = 0.5,
        retry_after: float = 1.0,
        idle_limit: int = 8,
        grants: bool = True,
        release: str | None = None,
    ):
        self.socket_path = Path(socket_path)
        #: Whether this client's process grants the store. The read door only asks; its worker grants.
        self.grants = grants
        #: The one release whose engine may answer this client; None takes an engine of any release.
        self.release = release
        self.hard_bound_ms = hard_bound_ms
        self.connect_timeout = connect_timeout
        self.retry_after = retry_after
        self.idle_limit = idle_limit
        self._idle: list[_Connection] = []
        self._lock = threading.Lock()
        self._grant_lock = threading.Lock()
        #: The epoch the worker granted, or None while the store is closed to the engine.
        self._epoch: int | None = None
        self._state = "starting"
        self._retry_at = 0.0
        self._engine: tuple[int, int | None] | None = None
        self._counts: Counter[str] = Counter()
        self._ids = itertools.count(1)

    # -- connections -------------------------------------------------------------------------------------

    def _reconcile(self, connection: _Connection, deadline: float) -> None:
        store = connection.hello.get("store") if isinstance(connection.hello.get("store"), dict) else {}
        open_epoch = store.get("epoch") if store.get("state") == "open" else None
        if open_epoch == self._epoch:
            return
        if self._epoch is None:
            frame = {"op": "close", "id": "grant", "epoch": open_epoch}
        else:
            frame = {"op": "reopen", "id": "grant", "epoch": self._epoch}
        if connection.call(frame, deadline).get("status") != "ok":
            raise EngineFailure("engine_protocol")

    def _checkout(self, deadline: float) -> _Connection:
        with self._lock:
            if self._idle:
                return self._idle.pop()
            if time.monotonic() < self._retry_at:
                raise EngineFailure("engine_unavailable")
        connection = self._reach(min(deadline, time.monotonic() + self.connect_timeout))
        try:
            if self.grants:
                with self._grant_lock:
                    self._reconcile(connection, deadline)
        except BaseException:
            connection.close()
            raise
        with self._lock:
            self._engine = (connection.pid, connection.started) if connection.pid else None
            self._state = "healthy"
        return connection

    def _reach(self, deadline: float) -> _Connection:
        """A new connection, to an engine of the release that this client asks for."""
        connection = _connect(self.socket_path, deadline)
        if self.release is not None and connection.release != self.release:
            connection.close()
            raise EngineFailure("engine_version")
        return connection

    def _checkin(self, connection: _Connection) -> None:
        with self._lock:
            if len(self._idle) < self.idle_limit:
                self._idle.append(connection)
                return
        connection.close()

    def _fail(self, connection: _Connection | None, reason: str) -> EngineReply:
        """Close what this request held, so a late reply is never read, and back off before reconnecting."""
        if connection is not None:
            connection.close()
        with self._lock:
            idle, self._idle = self._idle, []
            self._state = "restarting" if self._state == "healthy" else self._state
            # A wait that already runs is not extended: the refusals during it would keep it running for ever.
            now = time.monotonic()
            if now >= self._retry_at:
                self._retry_at = now + self.retry_after
            self._counts[reason] += 1
        for stale in idle:
            stale.close()
        return _fallback(reason)

    # -- requests ----------------------------------------------------------------------------------------

    def request(
        self,
        op: str,
        args: dict[str, Any],
        *,
        principal: dict[str, Any],
        budget_ms: int,
        guard_reserve_ms: int,
        store: dict[str, Any],
        digests: dict[str, Any] | None = None,
        state: dict[str, Any] | None = None,
        wait_ms: int | None = None,
        answer: Callable[[str, Any], Any] | None = None,
        rehearsal: bool = False,
    ) -> EngineReply:
        """Send one read request. Past its budget plus the hard bound, or past ``wait_ms``, it is given up.

        ``answer`` takes a question that the engine asks before it replies, and what the question is about. None from
        it, or an exception, says that nobody could look. The engine's status does not count a ``rehearsal``.
        """
        wait_ms = budget_ms + self.hard_bound_ms if wait_ms is None else wait_ms
        deadline = time.monotonic() + wait_ms / 1000
        frame = {
            "v": PROTOCOL_VERSION,
            "id": f"r{os.getpid()}-{next(self._ids)}",
            "op": op,
            "args": args,
            "principal": principal,
            "budget_ms": budget_ms,
            "guard_reserve_ms": guard_reserve_ms,
            "store": store,
            "digests": {"due_state": None, "governance": None, "access": None, "registry": None, **(digests or {})},
            "state": state or {},
            "answers": answer is not None,
            "rehearsal": rehearsal,
        }
        connection = None
        try:
            connection = self._checkout(deadline)
            told = connection.call(frame, deadline, answer)
        except EngineFailure as failure:
            if connection is None or failure.reason != "bad_frame":
                return self._fail(connection, failure.reason)
            # This one request is not JSON to the engine, such as one with a number past the largest float, or a text
            # that UTF-8 does not carry. The engine is well, so the other requests keep it.
            connection.close()
            with self._lock:
                self._counts[failure.reason] += 1
            return _fallback(failure.reason)
        except OSError:
            return self._fail(connection, "engine_exit")
        status, reason = told.get("status"), told.get("reason")
        if status not in {"served", "not_served", "error"}:  # nosemgrep: ep-word-membership -- the wire's closed status set
            return self._fail(connection, "engine_protocol")
        if reason == "bad_frame":
            # The engine ends the connection after this refusal, also when it could read the id of the request.
            connection.close()
        else:
            self._checkin(connection)
        with self._lock:
            self._counts["served" if status == "served" else str(reason)] += 1
        return EngineReply(
            status=status,
            reason=reason,
            reply=told.get("reply"),
            records=list(told.get("records") or []),
            intents=list(told.get("intents") or []),
            revision=told.get("revision"),
            timings=dict(told.get("timings") or {}),
        )

    def listing(self) -> str | None:
        """What the engine says of the vault's folder listing: ``kept``, ``unfinished`` where the last walk did not come to
        its end, ``walks`` while every read walks, ``busy`` or ``none``. Raises ``EngineFailure``."""
        return probe(self.socket_path).get("listing")

    # -- the store grant ---------------------------------------------------------------------------------

    def reopen_store(self, epoch: int, *, on_checkout: bool = False) -> None:
        """Grant the engine reads at ``epoch``. An engine that is not reachable now takes it at its handshake."""
        with self._grant_lock:
            self._epoch = epoch
            if not on_checkout:
                self._control({"op": "reopen", "id": "grant", "epoch": epoch}, CLOSE_BOUND_SECONDS)

    def close_store(self, epoch: int, bound: float = CLOSE_BOUND_SECONDS) -> bool:
        """Withdraw the grant and prove no engine reader remains. True once proven.

        The engine acknowledges only after it ended every window and closed every connection. Without that
        acknowledgement inside ``bound``, the engine is killed, since a file replace must not race its readers.
        """
        with self._grant_lock:
            self._epoch = None
            if self._control({"op": "close", "id": "grant", "epoch": epoch}, bound):
                return True
            return self._kill_engine(bound)

    def _control(self, frame: dict[str, Any], bound: float) -> bool:
        deadline = time.monotonic() + bound
        try:
            connection = _connect(self.socket_path, deadline)
        except EngineFailure as failure:
            if failure.engine is not None:
                with self._lock:
                    self._engine = failure.engine
            return False
        try:
            acknowledged = connection.call(frame, deadline).get("status") == "ok"
        except (EngineFailure, OSError):
            acknowledged = False
        with self._lock:
            if connection.pid:
                self._engine = (connection.pid, connection.started)
        connection.close()
        return acknowledged

    def _kill_engine(self, bound: float) -> bool:
        """Kill the engine the close reached or last talked to, if it is still that process; wait for its exit.

        True once no engine can be reading: the socket had no listener, or the engine is gone.
        """
        with self._lock:
            engine, idle, self._idle = self._engine, self._idle, []
        for stale in idle:
            stale.close()
        if engine is None:
            # The close found no listener and this client never reached an engine: none is alive behind it.
            return not _listening(self.socket_path)
        pid, started = engine
        if started is None:
            # The process's identity cannot be checked, so it is not killed and nothing is proven.
            return _process_start(pid) is None
        deadline = time.monotonic() + bound
        killed = False
        while _process_start(pid) == started:
            if time.monotonic() >= deadline:
                return False
            try:
                os.kill(pid, signal.SIGKILL)
                killed = True
            except ProcessLookupError:
                break
            time.sleep(0.01)
        if killed:
            with self._lock:
                self._counts["engine_killed"] += 1
        return True

    # -- status ------------------------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "reason": None,
                "summary": f"engine {self._state}",
                "socket": str(self.socket_path),
                "store_epoch": self._epoch,
                "counters": dict(sorted(self._counts.items())),
            }


_client: ReadEngineClient | None = None
_client_lock = threading.Lock()
# The cell owns its socket for one HTTP lifespan. Store replacement must close this client too.
cell_client: ReadEngineClient | None = None


def client() -> ReadEngineClient | None:
    """This process's client, when the manager supervises an engine for it and the switch allows one."""
    global _client
    if cell_client is not None:
        return cell_client
    path = os.environ.get(SOCKET_ENV)
    if not path:
        return None
    with _client_lock:
        if _client is not None and _client.socket_path == Path(path):
            return _client
        if availability().state is not None:
            return None
        from . import __version__, read_door

        if read_door.in_door():
            # An engine that an upgrade left running, or that came from another package, speaks for another release.
            _client = ReadEngineClient(
                path, grants=False, hard_bound_ms=read_door.ENGINE_LATE_MS, release=__version__)
        else:
            _client = ReadEngineClient(path)
        return _client


#: The epoch this worker grants. A restarted worker grants another one, which ends its predecessor's windows.
_EPOCH = secrets.randbelow(2**52) + 1


def open_store() -> None:
    """Grant the engine the store. The worker repeats it with each lease renewal, so a restarted engine, or one
    that ``close_store`` closed, opens again; the engine reads nothing while the read gate is closed."""
    current = client()
    if current is not None and current is cell_client:
        # A cell opens a fresh connection inside each gate window. Its handshake sends the
        # grant if needed, under the read's own deadline, including after a child restart.
        current.reopen_store(_EPOCH, on_checkout=True)
    elif current is not None:
        current.reopen_store(_EPOCH)


def close_store() -> None:
    """Prove that the engine holds no connection on the store, before a step replaces or removes its file.

    The step holds the read gate closed, so the engine reads nothing until the gate opens on the new file, and
    ``open_store`` grants the store again with the next lease renewal. In a process that serves no engine, nothing.
    """
    current = client()
    if current is not None:
        current.close_store(_EPOCH)


def status() -> dict[str, Any]:
    """The engine as this process sees it: absent, off, or its client's state and counters."""
    if cell_client is not None:
        return cell_client.status()
    found = availability()
    if found.state is not None:
        return found.status()
    current = client()
    if current is None:
        # The service manager supervises an engine for its worker only; no engine serves this process.
        return Availability("off", "unsupervised").status()
    return current.status()


# The frame inputs of a page read. The door computes them with the worker's own functions and the engine
# decides from them; none is the result of a read stage (plan D1). The engine refuses any value it does not
# handle, so a new configuration reads as `not_served`, never as a wrong reply.

#: Frontmatter keys whose presence makes a page read add fields or windows that the engine does not render, or that
#: decide whether the page may be read: raw protection, document containers
#: (`document_containers._remembered_unclaimed` is a per-process cache) and a text that goes on in further pages
#: (`extraction_parts.count_of`). The engine's port boundary, not vocabulary: a page that names one is refused.
UNPORTED_FRONTMATTER_KEYS = (  # nosemgrep: ep-word-set -- the port's own closed refusal set, see above
    "raw_protection", "container_member", "extraction_parts",
    *sorted(SHIPPED_LIFE_DATE_FIELDS),
)

#: Those of them that also change a read of the frontmatter alone, including the age derived by Python.
UNPORTED_HEADER_KEYS = (  # nosemgrep: ep-word-set -- a part of the closed set above
    "raw_protection", "container_member",
    *sorted(SHIPPED_LIFE_DATE_FIELDS),
)


def principal_frame(vault_root: str | os.PathLike[str], who: Any) -> dict[str, Any]:
    """The frame's ``principal``: who asks, and whether anything could be withheld from them."""
    import hashlib

    from .governance import connector_boundary, raw_protection

    root = Path(vault_root)
    owner = raw_protection.is_owner(who)
    try:
        ceiling = connector_boundary.ceiling(root, who)
    except connector_boundary.BoundaryUnavailable:
        ceiling = None
    # `connector_boundary.unrestricted` is `not ceiling(...).restricts`; the ceiling is read once for both.
    unrestricted = (
        owner
        and ceiling is not None
        and not ceiling.restricts
        and raw_protection.has_unrestricted_access(root, who)
    )
    return {
        "kind": who.principal_kind,
        "is_owner": owner,
        # Names the caller in the engine's log without carrying anything it could authenticate with.
        "hash": hashlib.sha256(repr(who).encode("utf-8")).hexdigest()[:16],
        "unrestricted": unrestricted,
        "ceiling": None if ceiling is None else {
            "denied_scope_ids": sorted(ceiling.denied),
            "read_view_scope": ceiling.view,
            "restricts": ceiling.restricts,
        },
    }


def held_fs_available(vault_root: str | os.PathLike[str]) -> bool:
    """Whether the worker's own held-filesystem acquisition works for this vault.

    The approval ledger a page read consults gives up when this fails (``procedure_approval.ledger``), and the
    engine renders no approval, so it refuses a read when the door sends false.
    """
    from . import held_fs

    try:
        acquired = held_fs.acquire(Path(vault_root))
        if not acquired.ok:
            return False
        acquired.require().close()
    except Exception:  # noqa: BLE001 - a probe that raises reads as unavailable, as the approval ledger reads it
        return False
    return True


def boundary_digest(vault_root: str | os.PathLike[str]) -> str:
    """The frame's ``digests.connector_boundary``: the signature the door re-checks before it releases a reply."""
    from .governance import connector_boundary

    return repr(connector_boundary.release_stamp(Path(vault_root)))


def _access_frame(root: Path) -> dict[str, Any]:
    """The access file, with its stamp when the worker's own load says that it hides no page.

    The stamp is taken first, so a file that changed after it no longer matches where the engine looks. A file that
    the worker cannot use gets a stamp that no file has, because the reply then needs the worker's warning to the owner
    and because a link without a target looks like no file to the engine.
    """
    from . import access

    stamp = access.policy_file_stamp(root)
    _fingerprint, tiers, closed = access.unbounded_policy_state(root)
    file = str(access.access_config_path(root))
    if access.unread_rules(root) is not None:
        return {"file": file, "harmless": [-1] * 5}
    harmless = isinstance(stamp, tuple) and not closed and not tiers["excluded"]
    return {"file": file, "harmless": list(stamp) if harmless else None}


def read_frame_state(
    vault_root: str | os.PathLike[str], *, surface_kind: str = "mcp", units: bool = False,
    args: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The frame's ``state.read``: the configuration and constants a page read decides by.

    Each value comes from the function or constant the worker's own read uses, so the two cannot drift
    apart; ``native/read-engine/src/read.rs`` names what it does with each. ``units`` adds the vocabulary of a
    read that asks for the units of a page (``read_engine_unit_state.wanted``). ``args`` are those of a page
    read, and add the words of the refusals that it can earn.
    """
    import hashlib
    from importlib import resources

    from . import (
        capabilities,
        cli_ops,
        commands,
        deferred_index,
        extraction_parts,
        find_parts,
        kbdir,
        link_providers,
        media_readings,
        memory_refs,
        note_types,
        ocr_facts,
        picture_pointers,
        picture_terms,
        preserve,
        procedure_approval,
        read_engine_refusals,
        read_engine_unit_state,
        reserved_paths,
        scene_frames,
        semantic_index,
        sensing,
        session_emission,
        skill_block,
        skill_files,
        source_corrections,
        vault,
        vault_skills,
    )
    from .collection_store import ownership
    from .governance import authorization_custody, policy, raw_protection
    from .vault_store import derivation, mode, rederive

    root = Path(vault_root)
    managed = kbdir.managed_root(root)
    bound = kbdir.bound()
    pack = resources.files("evermatter").joinpath("vocabulary", "packs", "core", note_types.PACK).read_bytes()
    descriptors = [
        descriptor
        for descriptor in reserved_paths.internal_state_registry()
        if descriptor.placement is not reserved_paths.StatePlacement.EXTERNAL_STATE
    ]
    return {
        "surface": {
            "kind": surface_kind,
            "links_by_title": capabilities.shows_links_by_title(),
            "sensing": sensing.enabled(),
        },
        "vault": {
            "root": str(root),
            "managed": str(managed),
            "managed_prefix": kbdir.managed_join(""),
            "store_mode": mode.store_mode_for_reads(root),
            # Unmanaged entries change which names sit below the managed root; the engine reads none.
            "layout": bound.layout.value if not bound.unmanaged else "unmanaged",
            "governance": str(policy.governance_root(root)),
            "policy_empty": policy.load(root).empty,
            "conflict_markers": [marker.lower() for marker in policy._CONFLICT_MARKERS],  # noqa: SLF001
            "access": _access_frame(root),
            "approvals": str(managed / procedure_approval.LEDGER_DIRNAME),
            "custody": any(
                os.environ.get(name)
                for name in (authorization_custody.KEYRING_FILE_ENV, authorization_custody.CONTROL_FILE_ENV)
            ),
            "held_fs": held_fs_available(root),
            "append_only": list(vault.APPEND_ONLY_KB_SUBPATHS),
            "layer_roots": list(ownership.layer_folders()),
        },
        "store": {
            "parser_version_key": rederive.PARSER_VERSION,
            "parser_version": semantic_index.PARSER_VERSION,
            "deferred_index": deferred_index.store_path(root).name,
            "visibility_generation_key": deferred_index._PENDING_VISIBILITY_GENERATION_KEY,  # noqa: SLF001
            # The engine reads the worker's mark from this file inside each window; None means none is shared.
            "custody_mark": session_emission.custody_mark_file(root),
            "underived_cap": derivation.UNDERIVED_CAP,
            "owner_schema_key": rederive.OWNER_SCHEMA,
            "link_rows": rederive.INBOUND_LINKS_OWNER_VERSION,
            "linking_pages": picture_pointers.READ_BUDGET.links,
        },
        "names": {
            "device_names": sorted(vault._RESERVED_DEVICE_NAMES),  # noqa: SLF001
            "identity_keys": list(memory_refs.IDENTITY_KEYS),
            "ref_prefix": memory_refs.REF_PREFIX,
            "not_found": cli_ops.remediation_for("NOT_FOUND"),
        },
        "links": {
            "title_refused": sorted(vault._LINK_TITLE_REFUSED),  # noqa: SLF001
            "picture": picture_terms.PICTURE_KIND,
            "budget": picture_pointers.READ_BUDGET.links,
        },
        "sources": {
            "corrections": str(source_corrections.receipt_root(root)),
            "parts": extraction_parts.FOLDER_SUFFIX,
            "frames": scene_frames.FRAMES_DIR_SUFFIX,
            "protected_prefix": raw_protection.PREFIX,
            "extracted": preserve._EXTRACTED_HEADING,  # noqa: SLF001
            "window": extraction_parts.WINDOW_CHARS,
            "passage": find_parts.MAX_PASSAGE_CHARS,
            "ends": [preserve.SIDECAR_PRESERVED_NOTES_SENTINEL, preserve.SIDECAR_ARTIFACT_SENTINEL],
            "withheld": preserve.SIDECAR_LOW_CONFIDENCE_SENTINEL,
            "notes": {
                "most": commands._WINDOW_NOTES_CHARS,  # noqa: SLF001
                "cut": commands._NOTES_CUT,  # noqa: SLF001
                "left_out": commands._NOTES_LEFT_OUT,  # noqa: SLF001
            },
            "readings": {
                "open": media_readings._OPEN,  # noqa: SLF001
                "close": media_readings._CLOSE,  # noqa: SLF001
                "note": media_readings.LEFT_OUT,
            },
            "ocr_text": ocr_facts._OCR_TEXT_PREFIX,  # noqa: SLF001
            "video_hosts": sorted({host for row in link_providers.rows() if row.route == "media-text" for host in row.hosts}),
        },
        "skills": {
            "follow": skill_block.FOLLOW,
            "mode": vault_skills.MODE_DEFAULT,
            "mode_change": skill_block.MODE_CHANGE,
            # A key that is there may give the skill another mode, whatever its value.
            "mode_keys": [vault_skills.DISABLE_MODEL_INVOCATION, vault_skills.USER_INVOCABLE, vault_skills.STATUS],
            "links": skill_block.MAX_LINKS,
            "files": {
                "listed": skill_files.BLOCK_FILES,
                "scanned": skill_files.SCAN_MAX,
                "sniffed": skill_files.SNIFF_BYTES,
                "relations": reserved_paths.RELATIONS_FILE_SUFFIX,
            },
        },
        "registry": {
            "note_types": hashlib.sha256(pack).hexdigest(),
        },
        "refuse_keys": list(UNPORTED_FRONTMATTER_KEYS),
        "refuse_header_keys": list(UNPORTED_HEADER_KEYS),
        "reserved": {
            "exact": sorted({name.lower() for descriptor in descriptors for name in descriptor.exact}),
            "trees": sorted({name.lower() for descriptor in descriptors for name in descriptor.trees}),
        },
        "scan_skip": {
            "names": sorted(vault.VAULT_SCAN_SKIP_DIRS),
            "prefixes": list(vault.VAULT_SCAN_SKIP_DIR_PREFIXES),
        },
        **read_engine_unit_state.frame(root, units=units),
        "refusals": read_engine_refusals.page_refusals(args) if args else {},
    }


def _released_whole(root: Path) -> bool:
    """Whether the policy and the access rules release every stored row to the caller, whatever its folder.

    The policy kernel decides each scope alone, and a row in several scopes gets the lowest of their decisions.
    So a policy whose every scope is released in full, with no option on the release, releases every row alike.
    A class policy needs each row's lineage, and an authorization session can name single rows: neither is whole.
    """
    from . import access
    from .governance import decisions, egress, policy, principal

    if access.unread_rules(root) is not None:
        # Beside a fault each process keeps the rules that it knew, so the worker may close a folder that is open here.
        return False
    who = principal.effective_principal()
    compiled = policy.load(root)
    _fingerprint, rules, blocked = access._policy_state(root)  # noqa: SLF001
    if (blocked or rules["excluded"] or compiled.blocked or compiled.class_scope_ids
            or who.verified_authorization_session is not None):
        return False
    purpose = None if compiled.empty else egress._declared_purpose(root, who, who.purpose)  # noqa: SLF001
    whole = (decisions.decide((scope,), audience=who.audience_id, purpose=purpose, policy=compiled)
             for scope in compiled.scopes)
    return all(decision.level >= egress.LEVEL_FULL and not decision.option_values for decision in whole)


def governance_digest(vault_root: str | os.PathLike[str]) -> str:
    """The frame's ``digests.governance``: what ``state.records`` decided a release by, which the door re-checks
    before it releases a reply.

    The stamps of the rules' files are in it too. A rule that was away while the engine read, and is back with the same
    bytes, leaves the content equal and the stamps not.
    """
    import hashlib

    from . import access, layout
    from .governance import connector_boundary, lifecycle, policy

    root = Path(vault_root)
    # The stamps come first, so a file that changes after them no longer matches at the release.
    stamps = access.policy_file_stamp(root), policy.files_stamp(root), connector_boundary.release_stamp(root)
    fingerprint, _rules, blocked = access._policy_state(root)  # noqa: SLF001
    parts = (stamps, layout.fold_selector_identity(policy.load(root).fingerprint), fingerprint, blocked,
             access.unread_rules(root), sorted(lifecycle.tombstoned_paths(root)))
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()


#: The first year whose zone offsets the frame lists. A row changed before it refuses in the engine.
_FIRST_OFFSET_YEAR = 2000


@functools.lru_cache(maxsize=4)
def _zone_offsets(zone: dt.tzinfo, today: dt.date) -> tuple[tuple[int, int], ...]:
    """Each UTC offset of ``zone`` up to ``today``, in seconds, with the Unix time that it starts to hold from.

    It compares the offset day by day, so it finds each change unless a zone changes twice within one day.
    """
    def offset(at: int) -> int:
        return round(dt.datetime.fromtimestamp(at, zone).utcoffset().total_seconds())

    day = 86_400
    at = round(dt.datetime(_FIRST_OFFSET_YEAR, 1, 1, tzinfo=dt.UTC).timestamp())
    end = round(dt.datetime(today.year, today.month, today.day, tzinfo=dt.UTC).timestamp()) + 2 * day
    found = [(at, offset(at))]
    for later in range(at + day, end, day):
        if offset(later) != found[-1][1]:
            low, high = later - day, later
            while high - low > 1:
                middle = (low + high) // 2
                low, high = (middle, high) if offset(middle) == found[-1][1] else (low, middle)
            found.append((high, offset(high)))
    return tuple(found)


def unreflected_counts(vault_root: str | os.PathLike[str]) -> dict[str, int | None]:
    """How many notes wait for a row, by the manifest path of each records collection in the store.

    It compares notes with rows, which is the slow part of a list of collections. So a caller with a deadline runs it
    beside the frame, and passes nothing where it is not ready.
    """
    from . import due_state, record_governance
    from .collection_store import preview, runtime

    root = Path(vault_root)

    def authorize(path: str) -> bool:
        return record_governance._authorize(root, path)  # noqa: SLF001

    def counts() -> dict[str, int | None]:
        with record_governance.authorization_pass(root):
            stored, _errors = preview.bound_writer(root).discover_collections(
                authorize_path=authorize, semantic_profile="records")
            found = due_state._collection_observation_coverages(  # noqa: SLF001
                root, (manifest.path for manifest in stored), authorize_path=authorize,
                manifests={manifest.path: manifest for manifest in stored})
        return {manifest.path: record_governance.observation_coverage(
            manifest, found[manifest.path], held=0)["unreflected"] for manifest in stored}

    return runtime.read_slice(root, counts)


def _list_members(root: Path, listing: Any, unreadable: list[Any]) -> str:
    """The last members of a list of the store's collections, which `record_governance._inventory_collections` reads
    from the vault's files: compact JSON text, for the engine to append as it is."""
    from . import capabilities, record_governance
    from . import structured_collections as collections
    from .collection_store import preview, runtime, views

    def owned(candidates: tuple[str, ...]) -> frozenset[str]:
        return runtime.read_slice(root, lambda: views.owned_view_paths(preview.bound_writer(root).connection, candidates))

    legacy, truncated = collections.discover_legacy_trackers(
        root, authorize_path=lambda path: record_governance._authorize(root, path),  # noqa: SLF001
        accounted_paths=set(), listing=listing, owned_paths=owned)
    route = capabilities.active_call_route("record_memory", {"action": "describe"})
    return json.dumps({
        "unreadable_manifests": [{"path": row.path, "error_code": row.code, "message": row.message}
                                 for row in unreadable],
        "legacy_trackers": [{"path": tracker.path, "inspect_only": tracker.inspect_only} for tracker in legacy],
        "truncated": {"collections": False, "unreadable_manifests": False, "legacy_trackers": truncated},
        **({"contract_route": {"tool": route["tool"], "arguments": route["args"]}} if "tool" in route else {}),
    }, ensure_ascii=False, separators=(",", ":"))


def name_rules(vault_root: Path) -> dict[str, Any]:
    """What makes the keys of the row-name index, for a recall and for a title search. The engine reads no index that was
    made by other rules, or that lacks a table, an index or a trigger."""
    from . import collection_profiles, row_name_index, row_names
    from .collection_store import schema

    stops = row_names.stopwords(vault_root)
    return {"version": row_name_index.SCHEMA_VERSION, "parts": sorted(row_name_index.schema_objects()),
            "rules": row_name_index.rules(stops), "stops": sorted(stops),
            "profile": collection_profiles.RECORDS_PROFILE.name, "instance": schema.META_INSTANCE_ID}


class FileCollections(NamedTuple):
    """The collections that are kept in files and that the caller of this request may read.

    ``files`` is None where nobody looked for them, as for a save that names its collection by its path. The engine then
    resolves no title."""

    owned: Proof
    listing: artifact_census.VaultListing | None
    files: list[CollectionManifest] | None
    unreadable: list[UnreadableManifest]


def file_collections(root: Path, owned: Proof, listing: artifact_census.VaultListing) -> FileCollections:
    """Find them in ``listing``. It is for this caller and this request alone, as what the caller may read decides it."""
    from . import record_governance
    from . import structured_collections as collections

    unreadable: list[UnreadableManifest] = []
    with record_governance.authorization_pass(root):
        files = collections.discover_file_manifests(
            root, owned, lambda path: record_governance._authorize(root, path),  # noqa: SLF001
            unreadable, listing=listing)
    return FileCollections(owned, listing, files, unreadable)


def records_frame_state(
    vault_root: str | os.PathLike[str], args: Mapping[str, Any], *, flat: bool, pending_saves: int,
    unreflected: dict[str, int | None] | None = None, found: FileCollections | None = None,
) -> dict[str, Any]:
    """The frame's ``state.records``: the release, the limits and the owner's day that a records query reads by.

    ``args`` are the call's leaf arguments, the same that the frame carries: some parts are only for a list of the
    collections, a lookup of a title or an aggregate. Each value comes from the function or constant that Python's own
    query uses, and ``native/read-engine/src/records.rs`` names what it does with each. ``flat`` is
    `command_surface.serves_no_rendered` for the call: the public `query_records` tool gets a flat page, and a call over
    REST, or one that names an output format, gets the whole query and the rows once more as a text. ``pending_saves``
    counts the saves of the caller's login that were still queued when the caller stopped waiting
    (`StoreServer._await_own_writes`): the engine does not wait, and refuses while there are any (``saves_pending``). ``unreflected`` is, for a list, the `unreflected_counts`: the
    engine refuses a list without them (``deadline``). ``found`` are the `file_collections` where this caller read them already.
    """
    from . import (
        collection_profiles,
        kbdir,
        measurement_units,
        memory_refs,
        query_data,
        read_engine_refusals,
        record_currency,
        record_governance,
        record_page,
        records_rows,
        row_name_index,
        row_names,
        vault,
    )
    from . import structured_collections as collections
    from .collection_store import ownership, title_lookup
    from .governance import artifact_census, egress, lifecycle, principal
    from .query_engine import ir
    from .vault_store import mode

    # A named output format gets Python's whole reply on every surface (`record_page.flat_request`).
    flat = flat and args.get("output_format") is None
    root = Path(vault_root)
    tombstones = lifecycle.tombstoned_paths(root)
    owned = ownership.current(root) if found is None else found.owned
    listing = artifact_census.vault_listing(root) if found is None else found.listing
    with record_governance.authorization_pass(root):
        files, unreadable = (file_collections(root, owned, listing) if found is None else found)[2:]
        # The engine lists the store's collections and refuses while one of them is not admitted yet.
        listed = args.get("action") == "inspect" and not files
        members = _list_members(root, listing, unreadable) if listed else None
    day = record_currency.owner_day(root)
    return {
        "flat": flat,
        "pending_saves": pending_saves,
        "store_mode": mode.store_mode_active(root),
        "admitted": sorted(owned.admitted),
        "released": _released_whole(root),
        # As `record_governance.LinkText.allowed` decides it: what a filter on a link reads of a dead one.
        "link_text": not egress.caller_restricted(root, principal=principal.effective_principal()),
        "tombstones": None if lifecycle.FAIL_CLOSED_TOMBSTONE in tombstones
        else sorted(value.casefold() for value in tombstones),
        "file_titles": None if files is None else sorted(
            vault.title_key(manifest.title) for manifest in files
            if manifest.semantic_profile == collection_profiles.RECORDS_PROFILE.name),
        "browse_hint": record_governance._BROWSE_HINT,  # noqa: SLF001
        "refusals": read_engine_refusals.records_refusals(root, args) if flat else {},
        "list": None if members is None else {"members": members, "unreflected": unreflected},
        "titles": {
            # As `title_lookup.lookup` chooses. The caller grants the engine the file.
            "names": {"file": row_name_index.SIDECAR_NAME, "rules": name_rules(root)}
            if row_names.enabled() and records_rows.edits_whole(root) else None,
            "default_rows": ir.Page().limit,
            "max_rows": title_lookup._MAX_PAGE,  # noqa: SLF001
            "max_collections": collections._MAX_DISCOVERY_CANDIDATES,  # noqa: SLF001
            "page_bytes": title_lookup._PAGE_WIRE_BYTES,  # noqa: SLF001
            "record_prefix": collections.RECORD_REF_PREFIX,
            "not_set_up": title_lookup._SUMMARIES["TITLE_LOOKUP_NOT_SET_UP"],  # noqa: SLF001
            "unsupported": title_lookup._SUMMARIES["TITLE_LOOKUP_UNSUPPORTED"],  # noqa: SLF001
        } if args.get("action") == "find_title" else None,
        "aggregate": {
            "max_distinct": query_data.PROFILE_MAX_DISTINCT,
            "compensated": sum([0.1] * 10) == 1.0,
        } if args.get("aggregate") else None,
        "filters": json.dumps(args.get("filters") or [], ensure_ascii=False, separators=(",", ":"))
        if args.get("aggregate") or not flat else None,
        "ref_prefix": memory_refs.REF_PREFIX,
        "managed_prefix": kbdir.managed_join(""),
        "units": measurement_units.symbols(root),
        "limits": {
            "default_rows": query_data.DEFAULT_LIMIT,
            "max_rows": query_data.HARD_ROW_CAP,
            "inference_rows": query_data.INFERENCE_ROWS,
            "page_bytes": record_page.BUDGET_BYTES,
            "row_overhead": record_page.ROW_OVERHEAD_BYTES,
            "max_row_bytes": record_page.max_row_bytes(),
            "response_bytes": query_data.MAX_RESPONSE_BYTES,
            "reserve": record_page.wrapper_reserve(),
            "links_reserve": 2 * record_governance.LINKS_WITHOUT_PAGE_MAX_BYTES,
        },
        "day": {"today": day.today.isoformat(), "offsets": _zone_offsets(day.zone, day.today)},
    }
