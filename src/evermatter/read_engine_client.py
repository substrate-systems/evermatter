"""Talk to the read engine, ``evermatter-read``, over its Unix domain socket.

The engine is a separate process that the service manager supervises (``read_engine_supervisor``). This module
owns the worker's side of the wire: the socket, the versioned handshake, the timeouts and the fallback. Every
failure is a reply that says Python serves, with a reason; nothing here raises into a request.

A frame is a 4-byte big-endian length, then one UTF-8 JSON object. The engine's side is
``native/read-engine/src/protocol.rs``; the integration test runs the two together.
"""

from __future__ import annotations

import itertools
import json
import os
import signal
import socket
import struct
import sysconfig
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: ``off`` (default), ``shadow`` or ``on``. Any other value is off, and status names it.
SWITCH_ENV = "EVERMATTER_READ_ENGINE"
#: The engine's socket. Only the service manager sets it, and only while it supervises an engine.
SOCKET_ENV = "EVERMATTER_READ_ENGINE_SOCKET"
_SWITCH_MODES = frozenset({"off", "shadow", "on"})  # nosemgrep: ep-word-set -- the setting's own closed set of values
BINARY_NAME = "evermatter-read"
SOCKET_NAME = "read-engine.sock"
#: Must equal the engine's ``PROTOCOL_VERSION``; a mismatch is refused at the handshake.
PROTOCOL_VERSION = 1
#: How long past the request's own budget the client waits before it gives the request up.
HARD_BOUND_MS = 1000
#: How long ``close_store`` waits for the engine's acknowledgement before it kills the engine.
CLOSE_BOUND_SECONDS = 2.0
MAX_REPLY_BYTES = 64 << 20
_HEADER = struct.Struct(">I")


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
        return {"state": self.state, "reason": self.reason, "summary": f"engine {self.state}: {self.reason}"}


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


def engine_binary(python: str | os.PathLike[str] | None = None) -> Path:
    """Where a release installs the engine: beside its interpreter, in its scripts directory.

    The interpreter path is not resolved: a virtual environment's ``python`` links to the base interpreter, whose
    directory is not the release's.
    """
    directory = Path(python).parent if python else Path(sysconfig.get_path("scripts"))
    return directory / BINARY_NAME


def availability(*, environ: Any = None, python: str | os.PathLike[str] | None = None, policy: Any = None) -> Availability:
    """Decide, without starting anything, whether an engine may run here and why not."""
    if os.name != "posix":
        return Availability("absent", "platform")
    binary = engine_binary(python)
    if not os.access(binary, os.X_OK):
        return Availability("absent", "not_installed")
    mode = switch(environ)
    if mode != "shadow" and mode != "on":
        return Availability("off", "switch" if mode == "off" else "switch_invalid")
    if policy is None:
        from . import runtime_resources

        policy = runtime_resources.resolve_policy()
    if policy.read_engine_memory_bytes is None:
        return Availability("off", "no_memory_grant")
    return Availability(None)


def file_identity(path: str | os.PathLike[str]) -> str:
    """The token a frame pins a store file with. A file replaced by rename gets a new one."""
    info = os.stat(path)
    return f"{info.st_dev}:{info.st_ino}"


def _send(sock: socket.socket, frame: dict[str, Any]) -> None:
    body = json.dumps(frame, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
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

    def call(self, frame: dict[str, Any], deadline: float) -> dict[str, Any]:
        try:
            _send(self.sock, frame)
        except OSError as error:
            raise EngineFailure("engine_exit") from error
        reply = _receive(self.sock, deadline)
        if reply.get("id") != frame.get("id"):
            raise EngineFailure("engine_protocol")
        return reply

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def _connect(path: Path, deadline: float) -> _Connection:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(max(0.001, deadline - time.monotonic()))
        try:
            sock.connect(os.fspath(path))
        except OSError as error:
            # Refused, missing or timed out; a close that needs proof asks _listening which one it was.
            raise EngineFailure("engine_unavailable") from error
        hello = {"op": "hello", "id": "hello", "v": PROTOCOL_VERSION}
        try:
            _send(sock, hello)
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


def probe(path: str | os.PathLike[str], timeout: float = 1.0) -> dict[str, Any]:
    """Handshake and read the engine's status on a fresh connection. Raises ``EngineFailure``."""
    deadline = time.monotonic() + timeout
    connection = _connect(Path(path), deadline)
    try:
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
    ):
        self.socket_path = Path(socket_path)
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
        connection = _connect(self.socket_path, min(deadline, time.monotonic() + self.connect_timeout))
        try:
            with self._grant_lock:
                self._reconcile(connection, deadline)
        except BaseException:
            connection.close()
            raise
        with self._lock:
            self._engine = (connection.pid, connection.started) if connection.pid else None
            self._state = "healthy"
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
            self._retry_at = time.monotonic() + self.retry_after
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
    ) -> EngineReply:
        """Send one read request. Past its budget plus the hard bound, the request is given up."""
        deadline = time.monotonic() + (budget_ms + self.hard_bound_ms) / 1000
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
        }
        connection = None
        try:
            connection = self._checkout(deadline)
            answer = connection.call(frame, deadline)
        except EngineFailure as failure:
            return self._fail(connection, failure.reason)
        except OSError:
            return self._fail(connection, "engine_exit")
        status, reason = answer.get("status"), answer.get("reason")
        if status not in {"served", "not_served", "error"}:  # nosemgrep: ep-word-membership -- the wire's closed status set
            return self._fail(connection, "engine_protocol")
        self._checkin(connection)
        with self._lock:
            self._counts["served" if status == "served" else str(reason)] += 1
        return EngineReply(
            status=status,
            reason=reason,
            reply=answer.get("reply"),
            records=list(answer.get("records") or []),
            intents=list(answer.get("intents") or []),
            revision=answer.get("revision"),
            timings=dict(answer.get("timings") or {}),
        )

    # -- the store grant ---------------------------------------------------------------------------------

    def reopen_store(self, epoch: int) -> None:
        """Grant the engine reads at ``epoch``. An engine that is not reachable now takes it at its handshake."""
        with self._grant_lock:
            self._epoch = epoch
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


def client() -> ReadEngineClient | None:
    """This process's client, when the manager supervises an engine for it and the switch allows one."""
    global _client
    path = os.environ.get(SOCKET_ENV)
    if not path:
        return None
    with _client_lock:
        if _client is not None and _client.socket_path == Path(path):
            return _client
        if availability().state is not None:
            return None
        _client = ReadEngineClient(path)
        return _client


def status() -> dict[str, Any]:
    """The engine as this process sees it: absent, off, or its client's state and counters."""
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

#: Frontmatter keys whose presence makes a page read add fields or windows that the engine does not render:
#: evidence and data files, governance companions, raw protection, binary artifacts and media, reading units,
#: document containers (`document_containers._remembered_unclaimed` is a per-process cache) and processing
#: state (`ocr_text_available`). The engine's port boundary, not vocabulary: a page that names one is refused.
UNPORTED_FRONTMATTER_KEYS = (  # nosemgrep: ep-word-set -- the port's own closed refusal set, see above
    "evidence_file", "data_file", "governance_companion", "raw_protection", "artifact_path", "binary_sha256",
    "binary_size", "media_type", "reading_units", "ocr_confidence", "container_member", "processing_state",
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


def read_frame_state(vault_root: str | os.PathLike[str], *, surface_kind: str = "mcp") -> dict[str, Any]:
    """The frame's ``state.read``: the configuration and constants a page read decides by.

    Each value comes from the function or constant the worker's own read uses, so the two cannot drift
    apart; ``native/read-engine/src/read.rs`` names what it does with each.
    """
    import hashlib
    from importlib import resources

    from . import (
        access,
        capabilities,
        deferred_index,
        kbdir,
        memory_refs,
        note_types,
        procedure_approval,
        reserved_paths,
        semantic_index,
        sensing,
        session_emission,
        vault,
    )
    from .collection_store import ownership
    from .governance import authorization_custody, policy
    from .governance import store as governance_store
    from .vault_store import derivation, mode, rederive

    root = Path(vault_root)
    managed = kbdir.managed_root(root)
    bound = kbdir.bound()
    sidecar = governance_store.sidecar_path(root)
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
            "store_mode": mode.store_mode_active(root),
            # Unmanaged entries change which names sit below the managed root; the engine reads none.
            "layout": bound.layout.value if not bound.unmanaged else "unmanaged",
            "governance": str(policy.governance_root(root)),
            "conflict_markers": [marker.lower() for marker in policy._CONFLICT_MARKERS],  # noqa: SLF001
            "absent": [
                str(managed / access.ACCESS_FILENAME),
                str(managed / procedure_approval.LEDGER_DIRNAME),
                *(f"{sidecar}{suffix}" for suffix in ("", "-wal", "-shm", "-journal")),
            ],
            "custody": any(
                os.environ.get(name)
                for name in (authorization_custody.KEYRING_FILE_ENV, authorization_custody.CONTROL_FILE_ENV)
            ),
            "held_fs": held_fs_available(root),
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
        },
        "names": {
            "device_names": sorted(vault._RESERVED_DEVICE_NAMES),  # noqa: SLF001
            "identity_keys": list(memory_refs.IDENTITY_KEYS),
            "ref_prefix": memory_refs.REF_PREFIX,
        },
        "registry": {
            "note_types": hashlib.sha256(pack).hexdigest(),
            "note_types_overlay": note_types.overlay_path(root).relative_to(root).as_posix(),
        },
        "refuse_keys": list(UNPORTED_FRONTMATTER_KEYS),
        "reserved": {
            "exact": sorted({name.lower() for descriptor in descriptors for name in descriptor.exact}),
            "trees": sorted({name.lower() for descriptor in descriptors for name in descriptor.trees}),
        },
        "scan_skip": {
            "names": sorted(vault.VAULT_SCAN_SKIP_DIRS),
            "prefixes": list(vault.VAULT_SCAN_SKIP_DIR_PREFIXES),
        },
    }
