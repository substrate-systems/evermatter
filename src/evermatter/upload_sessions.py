"""Resumable upload sessions: one file sent in parts, preserved once its SHA-256 matches.

`/upload/sessions` speaks the tus 1.0 core protocol with its creation,
expiration and termination extensions (see `server_transfer`). This module
holds the protocol's constants, which `handoff` advertises to an upload
handoff, and the session store under the routes: a `.part` file and a JSON record per
session, in a private directory under the vault's state directory, the same
shape as `held_uploads`. The client declares the whole file's length and
SHA-256 at creation; the server keeps a running SHA-256 in memory and, after a
restart, re-hashes the `.part` file once before it accepts more bytes.

A session is addressed by its id and authenticated by a 256-bit secret that
only the client holds; the record keeps its SHA-256. An unknown id, a missing
secret and a wrong one get the same answer. The record moves through
`receiving`, `verifying`, `committing`, then `committed` or `failed` with a
stable code. The final part returns at once and a background thread verifies
and commits. A mismatch or content that can never be preserved fails the
session and deletes its bytes, and the bytes are deleted after a commit. A
commit that fails for any other reason, such as a full disk or a lease handoff,
keeps the bytes and leaves the session `retryable`; the next read retries it.
When the vault was only busy or warming, the server also retries it after a wait
that doubles from 2 to 60 seconds, until the session expires. A per-session
file lock serialises appends, commit and cleanup across processes, and a
store-wide lock serialises creation.

A session expires `TTL_SECONDS` after its last accepted part. Delegated
Source offsets are published only after syncing the bytes, and terminal
Source receipts have their own retention window. The serving runtime sweeps
expired sessions at startup and in bounded batches while serving. An expired
lookup also cleans up its own session.
"""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import shutil
import sqlite3
import stat
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout

from . import held_uploads, media_capacity, private_state

log = logging.getLogger(__name__)

STORE_DIRNAME = "upload-sessions"
# Older session readers do not open this namespace or accept this ID prefix.
SOURCE_STORE_DIRNAME = "source-upload-sessions"
SOURCE_ID_PREFIX = "source-"
_RECEIPTS_DIRNAME = "receipts"
_SESSION_LOCK_SUFFIX = ".lock"
_COMMIT_WITNESS_SUFFIX = ".commit"
_PENDING_COMMIT_WITNESS_SUFFIX = ".commit-pending"
#: A session lives this long after its last accepted part.
TTL_SECONDS = 24 * 3600
# Wait five minutes between passes. A large store yields every 128 directory entries.
_SWEEP_INTERVAL_SECONDS = 5 * 60.0
_SWEEP_BATCH_SIZE = 128
_SWEEP_BATCH_PAUSE_SECONDS = 1.0
#: Bytes one request may carry: under the proxy edge's 100 MB body cap.
MAX_PATCH_BYTES = 64 * 1024 * 1024
#: The part a client sends: half of what one request may carry, the size `evermatter attach` sends.
PART_BYTES = MAX_PATCH_BYTES // 2
#: The largest file that one upload may hold, on every upload route of a standalone server.
#: `max_bytes_from_env` reads the setting; a Cloud cell keeps the gateway's own cap. A session
#: carries any size in parts and the disk checks bound what it stores, so the default only stops
#: a mistaken declaration; 10 GiB keeps a long recording.
DEFAULT_MAX_BYTES = 10 * 1024**3
MAX_BYTES_ENV = "EVERMATTER_UPLOAD_SESSION_MAX_BYTES"
#: The most that one request through the proxy edge carries: its 100 MB body cap. A ticket sends a
#: larger file in parts, so a raised single-request setting never routes it into the edge's refusal.
#: A deployment reached without that proxy may raise it.
DEFAULT_EDGE_REQUEST_BYTES = 100 * 1024 * 1024
EDGE_REQUEST_ENV = "EVERMATTER_UPLOAD_EDGE_MAX_BYTES"
#: The most that one plain `/upload` request carries. A larger file goes in parts through a session.
DEFAULT_SINGLE_REQUEST_BYTES = DEFAULT_EDGE_REQUEST_BYTES
SINGLE_REQUEST_ENV = "EVERMATTER_UPLOAD_MAX_BYTES"
#: The creation fields of a session that an upload ticket opens; the ticket fixes the rest.
TICKET_METADATA = ("filename", "sha256")
#: A save-bound ticket also fixes the file's name at issue, so its session names only the digest.
# nosemgrep: ep-word-set -- the creation route fixes this metadata key.
BOUND_TICKET_METADATA = ("sha256",)
#: Sessions one credential binding may keep open at once.
MAX_LIVE_PER_BINDING = 4
# Bound each login's timers and disk use without consuming its open upload slots.
MAX_ARRIVALS_PER_BINDING = 8
# Leave an hour for the last queued call before its 24-hour explicit claim can expire.
ARRIVAL_TTL_SECONDS = 23 * 3600
#: The route a session is created at; a session lives at `<SESSIONS_PATH>/<id>`.
SESSIONS_PATH = "/upload/sessions"
#: tus 1.0 (tus.io resumable-upload protocol): the version every request names.
TUS_VERSION = "1.0.0"
#: The session secret travels only in this header, never in a URL.
SECRET_HEADER = "Exomem-Upload-Secret"
#: The response header that carries a session's state, so a reader needs no body (HEAD has none).
STATE_HEADER = "Exomem-Upload-State"
#: A Cloud cell's mark on a 404 or 410 that it answers because it knows the session is gone. A header, not a
#: body field, because the rerun check is a HEAD. The gateway reads it, answers its own refusal with the same
#: code, and never relays it (add-cloud-upload-sessions D9).
CELL_REFUSAL_HEADER = "Exomem-Upload-Cell-Refusal"
SESSION_GONE = "UPLOAD_SESSION_GONE"
#: STATE_HEADER's verdicts for a save bound to the upload, the states its upload's status reads once the
#: arrival save answered: `saved` when the save kept the file, `held` when it refused and the bytes are still
#: held, `kept` when the save's input was kept to save later, `unknown` when its outcome is not known. None of
#: them is `failed`, which the session's own failure keeps. An unbound session reports its record's states.
STATE_SAVED = "saved"
STATE_ALREADY_SAVED = "already_stored"
STATE_HELD = "held"
STATE_KEPT = "kept"
STATE_UNKNOWN = "unknown"
#: The default lane of sessions created before lane selection was recorded.
LANE = "evidence"
#: `Upload-Metadata` keys that creation requires; `description`, `raw_protection` and
#: `archive` are optional.
# nosemgrep: ep-word-set -- the creation route fixes these metadata keys.
REQUIRED_METADATA = ("filename", "sha256", "scope", "category")

RECEIVING = "receiving"
VERIFYING = "verifying"
COMMITTING = "committing"
COMMITTED = "committed"
FAILED = "failed"
#: All bytes held and verified; the last commit failed for a reason other than the bytes.
RETRYABLE = "retryable"
SOURCE_RECEIPT_PENDING = "SOURCE_RECEIPT_PENDING"
_LIVE = (RECEIVING, VERIFYING, COMMITTING, RETRYABLE)
#: What the status of an upload says that its sender or its login ended.
_CANCELLED_REASON = "the upload was cancelled before it finished, so nothing was kept"
#: States a commit starts or resumes from.
_COMMITTABLE = (VERIFYING, COMMITTING, RETRYABLE)

_SESSION_ID = re.compile(r"[0-9a-f]{32}")
_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_CHUNK = 1024 * 1024
#: How long a session waits for an earlier part or failed worker to release its lock.
_LOCK_WAIT_SECONDS = 30.0
# A commit that ends retryable for a busy vault is started again by the server: first after
# `REATTEMPT_INITIAL_SECONDS`, then after twice the previous wait, to `REATTEMPT_MAX_SECONDS`.
REATTEMPT_INITIAL_SECONDS = 2.0
REATTEMPT_MAX_SECONDS = 60.0
# These parks can resolve without another request. Other codes wait for the client, or for expiry.
# nosemgrep: ep-word-set -- these are the vault's documented transient error codes.
_REATTEMPT_CODES = frozenset({
    "EVIDENCE_OUTCOME_UNKNOWN", "MUTATION_BUSY", "COLLECTION_STORE_BUSY", "MUTATION_WARMING",
    "UPLOAD_ORIGIN_BUSY", media_capacity.UPLOAD_SPACE_BUSY,
})
_now = time.time


def retries_itself(code: str) -> bool:
    """Whether the server retries a commit parked with `code` with no read of its session."""
    return code in _REATTEMPT_CODES


class SessionError(Exception):
    """A content-free refusal with the HTTP status the route answers, and the headers that it carries."""

    def __init__(
        self, code: str, reason: str, status: int, headers: dict[str, str] | None = None, *, gone: bool = False,
    ) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.status = status
        self.headers = headers or {}
        #: Only `open_session` sets it, for a session it knows is gone; a Cloud cell marks that answer.
        self.gone = gone


class CommitFailed(Exception):
    """A commit refused with a stable code.

    Unless `retryable`, the bytes can never be preserved as declared: the session
    fails and its bytes are deleted. A retryable refusal keeps them.
    """

    def __init__(self, code: str, reason: str, *, retryable: bool = False) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.retryable = retryable


def _not_found(*, gone: bool = False) -> SessionError:
    return SessionError("UPLOAD_SESSION_NOT_FOUND", "no upload session answers this request", 404, gone=gone)


def header_count(value: str) -> int | None:
    """Parse the protocol's non-negative byte count without unbounded integer conversion."""
    # A signed 64-bit byte count has at most 19 decimal digits.
    if value.isascii() and value.isdigit() and len(value) <= 19:
        return int(value)
    return None


def _positive_setting(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    if raw.isascii() and raw.isdigit() and int(raw) > 0:
        return int(raw)
    log.warning("%s is not a positive integer; using %d", name, default)
    return default


def max_bytes_from_env() -> int:
    """The largest file one upload may hold, and so the longest session; a malformed setting falls back to the default."""
    return _positive_setting(MAX_BYTES_ENV, DEFAULT_MAX_BYTES)


def single_request_max_bytes() -> int:
    """The most one plain `/upload` request carries, never more than one file may hold."""
    return min(_positive_setting(SINGLE_REQUEST_ENV, DEFAULT_SINGLE_REQUEST_BYTES), max_bytes_from_env())


def ticket_request_max_bytes() -> int:
    """The most that a ticket sends in one request: what the listener takes, within the proxy edge's limit."""
    return min(single_request_max_bytes(), _positive_setting(EDGE_REQUEST_ENV, DEFAULT_EDGE_REQUEST_BYTES))


def too_large(size: int, name: str = "this file") -> str:
    """The refusal for a file above the per-file cap: the cap, and on an owner's server the setting that raises it."""
    from .cloud_cell import cloud_mode_enabled
    from .env_compat import emitted_name

    cap = max_bytes_from_env()
    if cloud_mode_enabled():
        # A Cloud owner sets no server setting: the cap is the service's.
        return f"TOO_LARGE: {name} is {size:,} bytes and this Cloud vault keeps one file of at most {cap:,} bytes"
    return (f"TOO_LARGE: {name} is {size:,} bytes and this server keeps one file of at most {cap:,} bytes. "
            f"The server's {emitted_name(MAX_BYTES_ENV)} setting raises that limit")


def required_metadata(lane: str) -> tuple[str, ...]:
    """The fixed creation fields for each supported upload protocol lane."""
    if lane == "source":
        return ("filename", "sha256")
    if lane == LANE:
        return REQUIRED_METADATA
    raise ValueError("unsupported upload session lane")


def handoff(base_url: str, *, lane: str = LANE, ticket: bool = False) -> dict[str, Any]:
    """What an upload handoff tells a client about sessions under `base_url`.

    Only what a client needs to open and fill a session: values, no command, because
    every field here costs every caller's result. A session
    that an upload ticket opens takes only `TICKET_METADATA`.
    """
    return {
        "create_url": f"{base_url}{SESSIONS_PATH}",
        "protocol": f"tus {TUS_VERSION}",
        "resend_header": SECRET_HEADER,
        "max_part_bytes": MAX_PATCH_BYTES,
        "part_bytes": PART_BYTES,
        "max_bytes": max_bytes_from_env(),
        "metadata": list(TICKET_METADATA if ticket else required_metadata(lane)),
    }


@dataclass
class _Running:
    """Per-session process state: the running digest and a pending retry."""

    size: int = -1
    digest: Any = None
    parked: str | None = None  # the code of the park last recorded for a caller
    # The one pending re-attempt, and the wait that the next one gets.
    reattempt: threading.Timer | None = None
    reattempt_at: float = 0
    reattempt_wait: float = field(default_factory=lambda: REATTEMPT_INITIAL_SECONDS)
    reattempt_expiry: float | None = None


_RUNNING: dict[str, _Running] = {}
_RUNNING_LOCK = threading.Lock()


def _running(session_id: str) -> _Running:
    with _RUNNING_LOCK:
        return _RUNNING.setdefault(session_id, _Running())


def publications_idle() -> bool:
    """Whether no local session can be committing or retrying after ingress drains."""
    with _RUNNING_LOCK:
        return not _RUNNING


def _forget(session_id: str) -> None:
    with _RUNNING_LOCK:
        running = _RUNNING.pop(session_id, None)
    if running is not None and running.reattempt is not None:
        running.reattempt.cancel()


def _store(vault_root: Path, *, delegated: bool = False) -> Path:
    return private_state.store(vault_root, SOURCE_STORE_DIRNAME if delegated else STORE_DIRNAME)


def _existing_stores(vault_root: Path) -> Iterator[Path]:
    from .state_paths import vault_state_dir

    root = vault_state_dir(vault_root)
    for delegated in (False, True):
        if (root / (SOURCE_STORE_DIRNAME if delegated else STORE_DIRNAME)).exists():
            yield _store(vault_root, delegated=delegated)


def delegated_source(session_id: str) -> bool:
    return session_id.startswith(SOURCE_ID_PREFIX)


def valid_session_id(session_id: str) -> bool:
    return _SESSION_ID.fullmatch(session_id.removeprefix(SOURCE_ID_PREFIX)) is not None


def _witness_path(store: Path, session_id: str) -> Path:
    return store / f"{session_id}{_COMMIT_WITNESS_SUFFIX}"


def file_commit_witness_path(vault_root: Path, session_id: str) -> Path:
    """Locate a delegated Source commit witness without creating its store."""
    from .state_paths import vault_state_dir

    if not delegated_source(session_id) or not valid_session_id(session_id):
        raise ValueError("invalid Source upload session ID")
    return _witness_path(vault_state_dir(vault_root) / SOURCE_STORE_DIRNAME, session_id)


def pending_file_commit_witness(path: Path) -> Path:
    """Locate the seal's pending marker beside its witness."""
    return path.with_suffix(_PENDING_COMMIT_WITNESS_SUFFIX)


def _capsule_hex(value: str) -> bool:
    """The capsule half of a gateway's composite secret: lowercase hex that re-encodes to itself (D2)."""
    try:
        return bool(value) and len(value) % 2 == 0 and bytes.fromhex(value).hex() == value
    except ValueError:
        return False


def valid_session_secret(secret: str) -> bool:
    """A secret a client stores and resends unchanged: the cell secret, or a gateway's composite one."""
    if _SECRET.fullmatch(secret):
        return True
    # The contract splits the composite at the first colon; the cell secret itself never holds one.
    capsule, _, cell_secret = secret.partition(":")
    return _capsule_hex(capsule) and _SECRET.fullmatch(cell_secret) is not None


def _secret_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


_remove = private_state.remove


def _remove_session_payloads(store: Path, session_id: str) -> None:
    if delegated_source(session_id):
        witness = _witness_path(store, session_id)
        _remove(witness, pending_file_commit_witness(witness))
    _remove(store / f"{session_id}.part")


def _write_record(store: Path, record: dict) -> None:
    # `sweep` owns the `.tmp` temp; `.part` here is a session's bytes.
    delegated = store.name == SOURCE_STORE_DIRNAME
    private_state.write_record(store, record["id"], record, temp_suffix=".tmp", durable=delegated)
    if delegated:
        private_state.sync_directory(store)


def _finish(store: Path, record: dict, vault_root: Path | None) -> None:
    delegated = delegated_source(record["id"])
    if delegated:
        record = {**record, "expires": _now() + TTL_SECONDS}
    _write_record(store, record)
    _retire(store, record, vault_root)


def _retire(store: Path, record: dict, vault_root: Path | None) -> None:
    delegated = delegated_source(record["id"])
    if record.get("arrival"):
        from . import upload_handoff

        part = store / f"{record['id']}.part"
        now = _now()
        expired = _retirement_deadline(record) <= now
        if record["expires"] <= now:
            record = {**record, "expires": now + TTL_SECONDS}
            _write_record(store, record)
        try:
            held = upload_handoff.release_remedy(vault_root, record, part, expired=expired)
        except upload_handoff.UnprovenRemedy:
            if not expired:
                raise
            record = {**record, "state": FAILED, "uncertain": True, "expires": now + TTL_SECONDS,
                      "code": "UPLOAD_SESSION_EXPIRED", "reason": "The waiting copy expired."}
            _write_record(store, record)
            held = False
        if not held:
            held_uploads.release_arrival(vault_root, record["target"]["hold_secret"])
    if delegated:
        # Until the receipt move the hold is private. Keep the part so a restart can rebuild the remedy.
        receipts = store / _RECEIPTS_DIRNAME
        receipts.mkdir(mode=0o700, exist_ok=True)
        leaf = f"{record['id']}.json"
        os.replace(store / leaf, receipts / leaf)
        private_state.sync_directory(receipts)
        private_state.sync_directory(store)
    if record.get("arrival"):
        part.unlink(missing_ok=True)
        _release_credit(vault_root, record["id"])
    else:
        _remove_session_payloads(store, record["id"])
        _release_credit(vault_root, record["id"])
    _forget(record["id"])


def _session_lock(store: Path, session_id: str, *, timeout: float = 0) -> FileLock:
    """Use one native lock for all writers and cleanup of a live session."""
    # A handler and its worker may use the same instance from different threads.
    return FileLock(store / f"{session_id}{_SESSION_LOCK_SUFFIX}", timeout=timeout, thread_local=False)


def _read_record_at(store: Path, session_id: str, *, strict: bool = False) -> dict | None:
    """The session's record, or None. `strict` keeps None for a record file that does not exist: any other
    failure to read it, such as `EIO` or `EMFILE` on a busy cell, raises a retryable refusal instead."""
    try:
        record = json.loads((store / f"{session_id}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        if strict:
            raise SessionError("UPLOAD_SESSION_UNREADABLE", "the upload session cannot be read right now", 503) from exc
        return None
    if (not isinstance(record, dict) or record.get("id") != session_id
            or delegated_source(session_id) and not isinstance(record.get("source_handoff"), dict)):
        if strict:
            raise SessionError("UPLOAD_SESSION_UNREADABLE", "the upload session cannot be read right now", 503)
        return None
    return record


def _read_record(store: Path, session_id: str, *, strict: bool = False) -> dict | None:
    record = _read_record_at(store, session_id, strict=strict)
    if record is None and delegated_source(session_id):
        return _read_record_at(store / _RECEIPTS_DIRNAME, session_id, strict=strict)
    return record


def _part_size(part: Path) -> int:
    try:
        return part.stat().st_size
    except FileNotFoundError:
        return 0


def _drop(store: Path, session_id: str, vault_root: Path | None) -> None:
    """Remove the session under its lock. Never unlink the lock from its holder."""
    leaf = f"{session_id}.json"
    _remove_session_payloads(store, session_id)
    if vault_root is not None:
        media_capacity.release_commit_credit(vault_root, session_id)
    _remove(store / leaf)
    if delegated_source(session_id):
        _remove(store / _RECEIPTS_DIRNAME / leaf)
    _forget(session_id)


def _expiry_timestamp(record: dict | None) -> float | None:
    if record is None:
        return None
    try:
        expiry = float(record["expires"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return expiry if math.isfinite(expiry) else None


def _expired(record: dict, now: float) -> bool:
    expiry = _expiry_timestamp(record)
    return expiry is None or expiry <= now


def _retirement_deadline(record: dict) -> float:
    # A terminal write can extend receipt visibility, but it cannot extend private custody.
    return min(float(record["expires"]), record["created"] + ARRIVAL_TTL_SECONDS)


def _expire(store: Path, session_id: str, vault_root: Path | None, now: float, *, strict: bool = False) -> dict | None:
    """Clean up only when the part and commit are idle, after re-reading expiry."""
    with _session_lock(store, session_id):
        record = _read_record(store, session_id, strict=strict)
        expiry = _expiry_timestamp(record)
        if expiry is None:
            return None
        if record.get("arrival") and record["state"] in (FAILED, COMMITTED) and (store / f"{session_id}.json").exists():
            _retire(store, record, vault_root)
            return None
        if expiry > now:
            return record
        if record.get("arrival") and record.get("state") in _LIVE:
            _fail(store, record, "UPLOAD_SESSION_EXPIRED", "The waiting copy expired.", vault_root)
            return None
        _drop(store, session_id, vault_root)
    if record.get("state") in _LIVE:
        _end_ticket_arrival(record, vault_root, **_expiry_outcome(record))
    return None


def _expiry_outcome(record: dict) -> dict[str, str]:
    """The state, code and reason a ticket's status keeps when its session expires."""
    if record.get("state") == RECEIVING:
        return {"state": "failed", "code": "UPLOAD_SESSION_EXPIRED",
                "reason": "the upload expired before every part arrived, so nothing was kept"}
    if record.get("state") == COMMITTING:
        reason = ("the upload expired while its save was finishing; the save may have finished. "
                  "Check whether the file is already kept before sending it again")
        if record.get("code"):
            return {"state": "unknown", "code": record["code"], "reason": f"{reason}: {record.get('reason')}"}
        return {"state": "unknown", "code": "UPLOAD_SESSION_EXPIRED", "reason": reason}
    reason = "the upload expired before its save finished, so nothing was kept"
    if record.get("code"):
        return {"state": "failed", "code": record["code"], "reason": f"{reason}: {record.get('reason')}"}
    return {"state": "failed", "code": "UPLOAD_SESSION_EXPIRED", "reason": reason}


def sweep(vault_root: Path) -> None:
    """Remove expired sessions with their bytes, and anything a crash left behind."""
    now = _now()
    for store, path in _sweep_entries(vault_root):
        _sweep_entry(vault_root, store, path, now)


def _sweep_entries(vault_root: Path) -> Generator[tuple[Path, Path], None, None]:
    from . import upload_handoff
    from .state_paths import vault_state_dir

    for store in _existing_stores(vault_root):
        for directory in (store, store / _RECEIPTS_DIRNAME):
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        yield store, Path(entry.path)
            except FileNotFoundError:
                continue
    # Status expiry shares this bounded serving-runtime pass. Issuing a ticket reads none of these records.
    status = vault_state_dir(vault_root) / upload_handoff.STATUS_STORE_DIRNAME
    if status.exists():
        try:
            status = private_state.store(vault_root, upload_handoff.STATUS_STORE_DIRNAME)
            with os.scandir(status) as entries:
                for entry in entries:
                    yield status, Path(entry.path)
        except FileNotFoundError:
            pass


def _absent(*paths: Path | str, dir_fd: int | None = None) -> bool:
    for path in paths:
        try:
            os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        return False
    return True


def _reap_unix_lock(store: Path, leaf: str, live_names: tuple[str, str]) -> None:
    import fcntl

    root = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        observed = os.stat(leaf, dir_fd=root, follow_symlinks=False)
        if not stat.S_ISREG(observed.st_mode):
            return
        held = os.open(leaf, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
        try:
            opened = os.fstat(held)
            if not os.path.samestat(observed, opened):
                return
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if _absent(*live_names, dir_fd=root) and os.path.samestat(
                opened, os.stat(leaf, dir_fd=root, follow_symlinks=False)
            ):
                os.unlink(leaf, dir_fd=root)
        finally:
            os.close(held)
    finally:
        os.close(root)


def _reap_orphan_lock(store: Path, path: Path) -> None:
    sid = path.stem
    # Released workers may still use the legacy namespace. Only this protocol
    # owns the lock names of delegated sessions.
    if path.parent != store or not delegated_source(sid) or not valid_session_id(sid):
        return
    live_names = (f"{sid}.json", f"{sid}.part")
    # A Source receipt may outlive its lock. There is no live record or part to
    # mutate, and a retired ID cannot be used to create another session.
    try:
        if not _absent(*(store / name for name in live_names)):
            return
        if os.name == "nt":
            # Its native release attempts removal after closing the handle.
            if stat.S_ISREG(path.lstat().st_mode):
                with _session_lock(store, sid):
                    pass
        elif hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"):
            _reap_unix_lock(store, path.name, live_names)
    except (ImportError, OSError, Timeout):
        pass


def _sweep_entry(vault_root: Path, store: Path, path: Path, now: float) -> None:
    from . import upload_handoff
    from .cli_ops import OpError

    if store.name == upload_handoff.STATUS_STORE_DIRNAME:
        upload_handoff.sweep_status_entry(path, now)
        return
    if path.suffix == _SESSION_LOCK_SUFFIX:
        _reap_orphan_lock(store, path)
        return
    if path.suffix == ".json":
        if valid_session_id(path.stem):
            record = _read_record_at(path.parent, path.stem)
            if record is None and path.parent == store:
                # A receipt outlives its session, so only a live record ends this way.
                _remove_unparseable(store, path, now)
                return
            expiry = _expiry_timestamp(record)
            terminal = path.parent == store and record and record.get("arrival") and record["state"] in (FAILED, COMMITTED)
            if terminal or (expiry is not None and expiry <= now):
                try:
                    _expire(store, path.stem, vault_root, now)
                except Timeout:
                    pass
                except (OpError, OSError, SessionError, sqlite3.Error):
                    log.warning("expired upload session cleanup will retry", exc_info=True)
        return
    # These are the closed suffixes of session payloads and interrupted file writes.
    if path.suffix not in (".part", ".tmp", _COMMIT_WITNESS_SUFFIX, _PENDING_COMMIT_WITNESS_SUFFIX):
        return
    session_id = path.name.partition(".")[0]
    if not valid_session_id(session_id):
        return
    try:
        leaf = f"{session_id}.json"
        receipt_store = store / _RECEIPTS_DIRNAME
        recent = path.stat().st_mtime + TTL_SECONDS > now
        if recent and not (receipt_store / leaf).is_file():
            return
        with _session_lock(store, session_id):
            record = _read_record_at(store, session_id, strict=True)
            if (record is None and (receipt := _read_record_at(receipt_store, session_id, strict=True))
                    and receipt.get("arrival") and receipt["state"] in (FAILED, COMMITTED)):
                _remove(path)
                _release_credit(vault_root, session_id)
                return
            if recent:
                return
            if path.suffix == ".tmp" or (record and not record.get("arrival") and record.get("state") in (COMMITTED, FAILED)):
                _remove(path)
            elif record is None:
                # An unreadable record is not proof that its bytes are abandoned.
                if _absent(store / leaf, receipt_store / leaf):
                    _release_credit(vault_root, session_id)
                    _remove(path)
    except (OSError, SessionError, Timeout):
        pass


def _unparseable_since(path: Path, before: float) -> bool:
    """Whether the record file reads but does not parse, and was last written before `before`."""
    try:
        if path.stat().st_mtime >= before:
            return False
        json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return True
    except OSError:
        # A read that fails, such as `EIO` on a busy cell, is no proof that the record is broken.
        return False
    return False


def _remove_unparseable(store: Path, path: Path, now: float) -> None:
    """Remove a record that has not parsed for a whole session lifetime, so the session answers as gone.

    Every part and state change rewrites the record whole, so no write has reached it for that long, and the
    session would have expired by now. Until then `open_session` answers a retryable 503 for it. The part file
    goes on a later pass, as for any part whose record is gone.
    """
    try:
        with _session_lock(store, path.stem):
            if _unparseable_since(path, now - TTL_SECONDS):
                _remove(path)
    except (OSError, Timeout):
        pass


def run_expiry_sweep(vault_root: Path, stop: threading.Event) -> None:
    """Reclaim expired session files and idle mutation locks off the request path for the serving runtime."""
    from .mutation_lock_sweep import LockFolderSweep

    with closing(LockFolderSweep(vault_root)) as lock_files:
        while not stop.wait(_SWEEP_INTERVAL_SECONDS):
            try:
                # Keep the scan cursor across batches. Restarting at each pause would
                # repeatedly read the same names and strand older entries.
                with closing(_sweep_entries(vault_root)) as entries:
                    for count, (store, path) in enumerate(entries, start=1):
                        if stop.is_set():
                            return
                        _sweep_entry(vault_root, store, path, _now())
                        if count % _SWEEP_BATCH_SIZE == 0 and stop.wait(_SWEEP_BATCH_PAUSE_SECONDS):
                            return
            except OSError:
                log.warning("upload session expiry sweep could not finish", exc_info=True)
            lock_files.run_pass(stop)


@dataclass
class Session:
    """One authenticated session: its record as read, and its store."""

    store: Path
    record: dict
    vault_root: Path | None = None

    @property
    def id(self) -> str:
        return self.record["id"]

    @property
    def part(self) -> Path:
        return self.store / f"{self.id}.part"

    @property
    def length(self) -> int:
        return int(self.record["length"])

    @property
    def expires(self) -> float:
        return float(self.record["expires"])

    def offset(self) -> int:
        if self.record["state"] == RECEIVING:
            if delegated_source(self.id):
                return self.record.get("durable_offset", 0)
            return _part_size(self.part)
        return self.length

    def end_retries(self, ref: str) -> None:
        """End the save before another writer can redeem its intake row."""
        ended = {**self.record, "state": COMMITTED, "kept_as": ref}
        _write_record(self.store, ended)
        self.record.update(ended)

    def view(self) -> dict[str, Any]:
        """What `GET` answers: the state, and the receipt once committed."""
        out: dict[str, Any] = {}
        receipt = self.record.get("receipt")
        if isinstance(receipt, dict) and isinstance(receipt.get("outcome"), str):
            # A receipt that leads with the plain sentence keeps that lead in the read.
            out["outcome"] = receipt["outcome"]
        out.update({
            "state": self.record["state"],
            "offset": self.offset(),
            "length": self.length,
        })
        if self.record.get("code"):
            out["code"] = self.record["code"]
            out["reason"] = self.record.get("reason")
        if receipt is not None:
            out["receipt"] = receipt
        return out


def _open_commits(vault_root: Path) -> Iterator[tuple[Path, dict]]:
    """Each session whose bytes all arrived and whose commit has not ended: what a start resumes."""
    for store in _existing_stores(vault_root):
        for meta in store.glob("*.json"):
            record = _read_record_at(store, meta.stem)
            if record and _can_start(store, record):
                yield store, record


def startup_sweep(vault_root: Path) -> list[Session]:
    """At the serving runtime's start: sweep an existing store; return the commits to resume."""
    sweep(vault_root)
    return [Session(store, record, vault_root) for store, record in _open_commits(vault_root)]


def open_commit_count(vault_root: Path) -> int:
    """The commits that a start resumes and that have not ended yet; read-only `store.pending` counts them."""
    return sum(1 for _ in _open_commits(vault_root))


def create(
    vault_root: Path,
    *,
    binding: str,
    length: int,
    sha256: str,
    target: dict[str, Any],
    max_bytes: int,
    source_handoff: dict[str, Any] | None = None,
    recover_open: bool = False,
    supersede: bool = False,
    kind_missing: bool = False,
) -> tuple[Session, str]:
    """Open a session for `length` bytes and return it with its secret.

    `target` is what the commit needs (destination, filename, flags); the route
    has validated it. With `supersede`, the open first retires every older session
    that `supersedes` matches, so its slot and room come back before they are counted.
    The Cloud route fenced the commit's room before it spent the ticket, counting those
    sessions as free; when one of them stays, the open fences it again, on either route.
    `kind_missing` says that the sender named no kind. It is for the receipt alone, so it stays out of
    `target`, which decides what an open supersedes and which save a commit repeats.
    """
    if length < 0:
        raise SessionError("INVALID_UPLOAD", "`Upload-Length` must be a non-negative integer", 400)
    if length > max_bytes:
        raise SessionError("TOO_LARGE", f"a session holds at most {max_bytes:,} bytes", 413)
    if not _SHA256.fullmatch(sha256):
        raise SessionError("INVALID_UPLOAD", "`sha256` must be 64 lowercase hex digits", 400)
    # A ticket's session also carries the login that its issue recorded.
    owner = held_uploads.owner_fields({**(source_handoff or {}), "binding": binding})
    store = _store(vault_root)
    # The limit and the reservation count the sessions on disk, so creation is
    # serialised: two creates between the count and the write would both pass.
    try:
        with FileLock(store / ".create.lock", timeout=_LOCK_WAIT_SECONDS):
            if source_handoff is not None:
                store = _store(vault_root, delegated=True)
                private_state.sync_directory(store.parent)
            # Inside the create lock, so no other open counts the slots and room in between.
            if supersede and not _retire_superseded(vault_root, supersedes(
                    held_uploads.owners(owner), sha256, target)):
                # An older session stayed with the room that the precheck counted as free. This refusal comes
                # before any record, so the route gives the ticket back.
                require_commit_room(vault_root, length, target)
            return _create_locked(vault_root, store, owner, length, sha256, target, source_handoff, recover_open, kind_missing)
    except Timeout as exc:
        raise SessionError("UPLOAD_SESSION_BUSY", "another upload session is being opened", 409) from exc


def supersedes(
    bindings: tuple[str, ...], sha256: str, target: dict[str, Any], *, forecast: bool = False,
) -> Callable[[dict], bool]:
    """Match the older sessions that a new session for this owner, digest and target retires.

    The same login sending the same file to the same place again has given up its older send, which a sandbox
    reset or a lost session file leaves holding its declared length and a slot until it expires. Only a session
    still receiving parts is retired: one with every byte is verifying or saving them. A `forecast` runs at ticket
    issue, before the open names its whole target: there the target's own fields decide, and the open checks again.
    """
    # The record keeps its target as JSON, so compare it with the same form of the new one.
    wanted = json.loads(json.dumps(target))

    def matches(record: dict) -> bool:
        held = record.get("target")
        if (record.get("state") != RECEIVING or not held_uploads.owned_by(record, bindings)
                or record.get("sha256") != sha256 or not isinstance(held, dict)):
            return False
        if forecast:
            return all(held.get(key) == value for key, value in wanted.items())
        return held == wanted

    return matches


def _retire_superseded(vault_root: Path, replaces: Callable[[dict], bool]) -> bool:
    """Retire every live session that `replaces` matches; whether every match was retired."""
    return not _retire_receiving(
        vault_root, replaces, code="UPLOAD_SESSION_SUPERSEDED",
        reason="a newer upload of the same file to the same place replaced this one, so nothing was kept from it")[1]


def withdraw_receiving(vault_root: Path, name: str, bindings: tuple[str, ...]) -> int | None:
    """End this login's own upload in parts that still waits for bytes; the bytes it had, or None when there is none.

    Only a session in state `receiving` ends, and under its own lock. An upload whose bytes all came is being saved,
    and a part that is being written now keeps its session: both read `HELD_UPLOAD_BUSY`.
    """
    ended, stayed = _retire_receiving(
        vault_root, lambda record: (record.get("state") == RECEIVING and held_uploads.owned_by(record, bindings)
                                    and _ticket_status_name(record) == name),
        code="UPLOAD_CANCELLED", reason=_CANCELLED_REASON)
    if stayed:
        raise held_uploads.HeldUploadError(
            "HELD_UPLOAD_BUSY", "A part of this file is arriving now, so the upload cannot be ended yet. Try again shortly.")
    return sum(int(record.get("durable_offset", 0)) for record in ended) if ended else None


def _retire_receiving(
    vault_root: Path, matches: Callable[[dict], bool], *, code: str, reason: str,
) -> tuple[list[dict], bool]:
    """Retire every live session that `matches`, with its bytes, slot and commit credit, and settle its status.

    The retired records, and whether a match stayed: one that a part holds, that a part completed since the scan, or
    whose cleanup fails.
    """
    from .cli_ops import OpError

    retired = []
    stayed = False
    for existing_store in _existing_stores(vault_root):
        for meta in existing_store.glob("*.json"):
            record = _read_record_at(existing_store, meta.stem)
            if not record or _expired(record, _now()) or not matches(record):
                continue
            try:
                with _session_lock(existing_store, record["id"]):
                    # Re-read under the lock: a part may have completed it since the scan.
                    current = _read_record_at(existing_store, record["id"])
                    if current is not None and not _expired(current, _now()) and matches(current):
                        _drop(existing_store, current["id"], vault_root)
                        retired.append(current)
                        continue
            except Timeout:
                # A part is being written to it now, so its sender is still there: that session stays.
                pass
            except (OpError, OSError, sqlite3.Error):
                # An open goes on and counts what remains; expiry retires the session as before.
                log.warning("an upload session could not be retired", exc_info=True)
            # Matched in the scan, when an open's precheck counted its room as free, and not retired now.
            stayed = True
    for record in retired:
        _end_ticket_arrival(record, vault_root, state="failed", code=code, reason=reason)
    return retired, stayed


def _open_sessions(
    vault_root: Path, now: float, *, bindings: tuple[str, ...] = (), replaces: Callable[[dict], bool] | None = None,
    arrivals: bool = False,
) -> tuple[int, int, int]:
    """Count one owner's live sessions, sum the bytes every receiving session has still to send, and the reclaimable.

    `bindings` are the owner's values (`held_uploads.owners`); without them no session counts as the owner's. Those
    unsent bytes are already promised to the vault's volume, so every room check subtracts them. A session that
    `replaces` matches is one the new open will retire: it takes no slot and promises no bytes, and the bytes it has
    received come back as free bytes, which the last figure sums.
    """
    live = 0
    unsent = 0
    reclaimed = 0
    # The legacy flat directory stays readable by previous workers. Delegated
    # receipts live outside this scan, and cleanup stays outside the create lock.
    for existing_store in _existing_stores(vault_root):
        for meta in existing_store.glob("*.json"):
            record = _read_record_at(existing_store, meta.stem)
            if not record or record.get("state") not in _LIVE or _expired(record, now):
                continue
            existing = Session(existing_store, record)
            if replaces is not None and replaces(record):
                reclaimed += _part_size(existing.part)
                continue
            if held_uploads.owned_by(record, bindings) and bool(record.get("arrival")) == arrivals:
                live += 1
            if record.get("state") == RECEIVING:
                unsent += max(int(record.get("length") or 0) - existing.offset(), 0)
    return live, unsent, reclaimed


def _bound_session_id(ticket_sha256: str) -> str:
    return SOURCE_ID_PREFIX + ticket_sha256[:32]


def _create_locked(
    vault_root: Path, store: Path, owner: dict[str, str], length: int, sha256: str, target: dict[str, Any],
    source_handoff: dict[str, Any] | None, recover_open: bool, kind_missing: bool,
) -> tuple[Session, str]:
    now = _now()
    live, reserved, _ = _open_sessions(vault_root, now, bindings=held_uploads.owners(owner))
    if live >= MAX_LIVE_PER_BINDING:
        raise SessionError(
            "UPLOAD_SESSION_QUOTA",
            f"at most {MAX_LIVE_PER_BINDING} upload sessions may be open at once. An open upload of this vault "
            f"expires {TTL_SECONDS // 3600} hours after its last part, or after it opened if no part arrived; "
            "finish an open one by sending its file again, or wait for it to expire",
            429,
        )
    with _vault_upload_room(vault_root) as room:
        if room is not None:
            same_volume = store.stat().st_dev == vault_root.stat().st_dev
            room.require(length + (reserved if same_volume else 0), upload_size=length)
    if reserved + length > shutil.disk_usage(store).free:
        raise SessionError("UPLOAD_SESSION_NO_SPACE", "not enough free disk space for this upload", 507)
    prefix = SOURCE_ID_PREFIX if source_handoff is not None else ""
    ticket_sha256 = source_handoff["ticket_sha256"] if recover_open and source_handoff is not None else None
    session_id = _bound_session_id(ticket_sha256) if ticket_sha256 is not None else prefix + secrets.token_hex(16)
    secret = secrets.token_urlsafe(32)
    record = {
        "id": session_id,
        **owner,
        "secret_sha256": _secret_hash(secret),
        "length": length,
        "sha256": sha256,
        "target": target,
        # An empty upload is complete when it is created (tus 1.0 creation).
        "state": RECEIVING if length else VERIFYING,
        "created": now,
        "expires": now + TTL_SECONDS,
        **({"kind_missing": True} if kind_missing else {}),
        **({"source_handoff": source_handoff, "durable_offset": 0} if source_handoff is not None else {}),
    }
    if ticket_sha256 is not None:
        # A spent ticket can locate the record but must go through the checked open route to read its secret.
        record["open_secret"] = secret
    part = store / f"{session_id}.part"
    # A startup sweep uses the same lock when it finds a part before its record.
    with _session_lock(store, session_id, timeout=_LOCK_WAIT_SECONDS):
        descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0), 0o600)
        os.close(descriptor)
        try:
            # A session can wait for its first part past the original ticket's expiry.
            keep_status(vault_root, record)
            _write_record(store, record)
        except BaseException:
            _remove(part)
            raise
        running = _running(session_id)
        running.size, running.digest = 0, hashlib.sha256()
    return Session(store, record, vault_root), secret


def arrival_id(name: str) -> str:
    return _bound_session_id(_secret_hash(name))


def arrival_record(root: Path, name: str) -> dict | None:
    store, sid = _store(root, delegated=True), arrival_id(name)
    record = _read_record(store, sid, strict=True)
    if record and record.get("arrival") and _ticket_status_name(record) == name:
        record["retired"] = (store / _RECEIPTS_DIRNAME / f"{sid}.json").is_file()
        return record
    return None


def admit_arrival(root: Path, held: dict, ticket: dict, committer: Committer) -> dict | None:
    """Publish a complete session before the first save. Only an unadmitted send takes the ordinary path."""
    from . import upload_handoff

    handoff = ticket["source_handoff"]
    name, owner = handoff["status"], held_uploads.owner_fields(handoff)
    sid, length = arrival_id(name), held["size"]
    now = _now()
    record = {
        "id": sid, **owner, "source_handoff": handoff, "arrival": True,
        "length": length, "durable_offset": length, "sha256": held["hash"],
        "target": {"hold": True, "lane": held["lane"], "save": ticket["save"],
                   "hold_secret": held_uploads._reference_secret(held["file"]["download_url"]),
                   "filename": held["file"]["file_name"], "content_type": held["content_type"]},
        "state": VERIFYING, "created": now, "expires": now + ARRIVAL_TTL_SECONDS,
    }
    try:
        upload_handoff.source_principal(root, record)
        store = _store(root, delegated=True)
        locked = _session_lock(store, sid, timeout=_LOCK_WAIT_SECONDS).acquire()
    except (ValueError, OSError):
        return None
    with locked:
        session = Session(store, record, root)
        linked = False
        try:
            with FileLock(_store(root) / ".create.lock", timeout=_LOCK_WAIT_SECONDS):
                count, reserved, _ = _open_sessions(
                    root, now, bindings=held_uploads.owners(owner), arrivals=True)
                if (count >= MAX_ARRIVALS_PER_BINDING or reserved + 2 * length >= shutil.disk_usage(store).free
                        or _read_record(store, sid, strict=True)):
                    return None
                with media_capacity.commit_credit(sid), _vault_upload_room(root, reserve=True) as room:
                    if room is not None:
                        room.require(2 * length + reserved, upload_size=length)
                    private_state.sync_directory(store.parent)
                    if not upload_handoff.extend_status(root, name, session.expires):
                        raise OSError("the ticket status could not be extended")
                    # Until the live rename the hold owns the file. A stop can leave only an orphan part.
                    if session.part.exists():
                        session.part.unlink()
                    linked = held_uploads.link_arrival(root, record["target"]["hold_secret"], session.part)
                    if room is not None:
                        room.reserve_commit(length, 1, incoming=length, offset=0)
                    _write_record(store, record)
        except (ValueError, OSError, SessionError):
            if not _read_record_at(store, sid, strict=True):
                _remove(session.part)
                _release_credit(root, sid)
                return None
        ticket["admitted"] = True
        running = _running(sid)
        running.reattempt_expiry = session.expires
        _commit(store, sid, committer, None, running, root, linked=linked, arrival=True)
        current = arrival_record(root, name)
        if current["state"] == COMMITTED and current.get("retired") and current.get("receipt"):
            return current["receipt"]
        if current.get("uncertain") or current["state"] != RETRYABLE:
            return {"outcome": upload_handoff.SENT_UNKNOWN,
                    "diagnostics": {"status": name, "save": {"state": "unknown"}}}
        return {"outcome": upload_handoff.arrival_wait(session.expires),
                "diagnostics": {"status": name, "save": {"state": "waiting", "code": current["code"]}}}


def cancel_arrival(root: Path, name: str, bindings: tuple[str, ...]) -> int:
    try:
        record = arrival_record(root, name)
        if not held_uploads.owned_by(record, bindings):
            raise held_uploads._unavailable()
        store = _store(root, delegated=True)
        with _session_lock(store, arrival_id(name)):
            record = arrival_record(root, name)
            if not held_uploads.owned_by(record, bindings) or record["state"] not in _LIVE:
                raise held_uploads._unavailable()
            _fail(store, record, "UPLOAD_CANCELLED", "The waiting copy was cancelled.", root)
            return record["length"]
    except (Timeout, OSError, SessionError) as error:
        raise held_uploads.HeldUploadError("HELD_UPLOAD_BUSY", "The upload is busy. Check its status shortly.") from error


def find_bound_session(
    vault_root: Path, *, ticket_sha256: str, length: int, sha256: str,
) -> tuple[Session, str] | None:
    """Read an existing matching opening record. The caller must recheck the issuing login before returning it."""
    store = _store(vault_root, delegated=True)
    record = _read_record(store, _bound_session_id(ticket_sha256))
    if (record is None or _expired(record, _now()) or record["source_handoff"].get("ticket_sha256") != ticket_sha256
            or record.get("length") != length or record.get("sha256") != sha256):
        return None
    secret = record.get("open_secret")
    if not isinstance(secret, str) or not valid_session_secret(secret):
        return None
    return Session(store, record, vault_root), secret


def open_session(vault_root: Path, session_id: str, secret: str | None) -> Session:
    """The session this id and secret name; anything else is one `NOT_FOUND`.

    Each refusal here knows the session is gone (`SessionError.gone`): no record, a secret that does not match,
    or an expired session. A record that cannot be read is no such proof, so it answers a retryable 503.
    """
    delegated = delegated_source(session_id)
    if not valid_session_id(session_id) or not valid_session_secret(secret or ""):
        raise _not_found(gone=True)
    store = _store(vault_root, delegated=delegated)
    record = _read_record(store, session_id, strict=True)
    if record is None or not hmac.compare_digest(
        str(record.get("secret_sha256")).encode(), _secret_hash(str(secret)).encode()
    ):
        raise _not_found(gone=True)
    now = _now()
    expiry = _expiry_timestamp(record)
    if expiry is None:
        raise _not_found(gone=True)
    if expiry <= now:
        try:
            record = _expire(store, session_id, vault_root, now, strict=True)
        except Timeout:
            # A part or the commit holds the session, so its expiry may still move: no proof that it is gone.
            raise SessionError("UPLOAD_SESSION_EXPIRED", "this upload session has expired", 410) from None
        if record is None:
            raise SessionError("UPLOAD_SESSION_EXPIRED", "this upload session has expired", 410, gone=True)
    return Session(store, record, vault_root)


def _reconcile_source_part(session: Session) -> None:
    """Sync a recoverable tail before its offset becomes visible to other requests."""
    try:
        size = _part_size(session.part)
        offset = session.offset()
        if size == offset:
            return
        if not offset <= size <= session.length:
            raise SessionError("UPLOAD_SESSION_BUSY", "the held upload needs recovery", 503)
        with session.part.open("r+b") as source:
            os.fsync(source.fileno())
        record = {**session.record, "durable_offset": size, "expires": _now() + TTL_SECONDS}
        if size == session.length:
            record["state"] = VERIFYING
        _write_record(session.store, record)
    except OSError as exc:
        raise SessionError("UPLOAD_SESSION_BUSY", "the held upload could not be synced", 503) from exc
    session.record = record


def awaits_bytes(session: Session) -> bool:
    """Whether the session still waits for bytes from its sender: the only session that a read-only vault refuses.

    A session whose bytes all arrived, or that has ended, is admitted work (OpenSpec name-the-serving-vault D12).
    """
    return session.record["state"] == RECEIVING and session.offset() < session.length


def held_offset(session: Session) -> int:
    """The offset once any part still being written has landed, so a resume starts there."""
    if session.record["state"] != RECEIVING:
        return session.offset()
    try:
        with _session_lock(session.store, session.id, timeout=_LOCK_WAIT_SECONDS):
            current = _read_record(session.store, session.id)
            if current is None:
                raise _not_found()
            session.record = current
            if current["state"] == RECEIVING and delegated_source(session.id):
                _reconcile_source_part(session)
            return session.offset()
    except Timeout as exc:
        raise SessionError("UPLOAD_SESSION_BUSY", "a part of this upload is still being written", 409) from exc


def delete(session: Session) -> None:
    """Cancel a session and delete its bytes; a commit in flight is not cancelled."""
    committing = SessionError("UPLOAD_SESSION_COMMITTING", "this upload is being committed", 409)
    try:
        with _session_lock(session.store, session.id):
            current = _read_record(session.store, session.id)
            if current is not None and current.get("state") in (VERIFYING, COMMITTING):
                raise committing
            _drop(session.store, session.id, session.vault_root)
    except Timeout as exc:
        raise committing from exc
    _end_ticket_arrival(current or session.record, session.vault_root, state="failed", code="UPLOAD_CANCELLED",
                        reason=_CANCELLED_REASON)


@contextmanager
def _vault_upload_room(vault_root: Path, *, reserve: bool = False):
    from .cli_ops import OpError

    try:
        with media_capacity.upload_room(vault_root, reserve=reserve) as room:
            yield room
    except OpError as error:
        from .disk_report import explain_refusal, retry_headers

        # The refusal is explained here, after the allocation lock is released; `Retry-After` is set only when waiting can help.
        explain_refusal(error)
        raise SessionError(error.code, error.message, 503, retry_headers(error)) from error


def require_commit_room(
    vault_root: Path, length: int, target: dict[str, Any], *, replaces: Callable[[dict], bool] | None = None,
) -> None:
    """Before a Cloud session ticket is spent, fence the peak its commit reserves (add-cloud-upload-sessions D6).

    `reserve_commit` charges `allocated(length) * copies` at commit; the same peak is required
    here through `require`, with no credit row, because the session that names a credit does not
    exist yet. A container's member sizes join only at commit, which re-checks them. The refusal
    names the room and leaves the ticket usable.

    A served cell without an upload floor keeps no room ledger, so there the parts and the commit's
    copies meet the volume's free bytes directly, less the bytes other open sessions have still to send.
    A held session's file reaches the vault through a save that copies it at least twice and checks no
    room on a Cloud cell: the save that redeems the hold, or the save on arrival of a destination. A
    session without a hold, such as a Source that commits itself, copies only its commit's stages.
    `replaces` matches the older sessions that this one's open retires, whose room counts as free.
    """
    if not media_capacity.managed_allocations(vault_root):
        copies = commit_copy_count(vault_root, target)
        if target.get("hold"):
            # A hold's save spools the file to TMPDIR (the vault's volume on a cell), then copies that into a stage.
            copies = max(2, copies)
        _, unsent, reclaimed = _open_sessions(vault_root, _now(), replaces=replaces)
        room = shutil.disk_usage(vault_root).free + reclaimed - unsent
        if length * (copies + 1) > room:
            largest = max(room, 0) // (copies + 1)
            raise SessionError(
                "UPLOAD_SESSION_NO_SPACE",
                f"the vault can take a file of at most {largest:,} bytes now, so nothing was kept. "
                f"Tell the person that {largest:,} bytes is the largest file the vault can take now",
                507,
            )
        return
    copies = commit_copy_count(vault_root, target)
    if not copies:
        return
    with _vault_upload_room(vault_root) as room:
        if room is None:
            return
        peak = room.allocated(length) * copies
        if peak > 0 and room.free - room.reserved - peak < room.floor_for(length):
            held = f" Other uploads have reserved {room.reserved:,} bytes." if room.reserved else ""
            raise SessionError(
                "UPLOAD_SESSION_NO_SPACE",
                f"the vault has {room.free:,} free bytes and a {room.floor_for(length):,}-byte floor.{held} "
                f"This upload needs {peak:,} bytes at commit, so nothing was kept",
                507,
            )


def _redeemed_later(target: dict) -> bool:
    """A hold without a destination: its commit only holds the file, and a later save copies it into the vault."""
    return bool(target.get("hold")) and "destination" not in target


def commit_copy_count(vault_root: Path, target: dict) -> int:
    """Count the stages that coexist on the vault volume before a session's commit installs."""
    from . import add, original_pool, preserve, vault

    if target.get("archive") is not None:
        # A member upload meters the actual compressed output and can reuse existing blobs.
        return 0
    if _redeemed_later(target):
        # The commit links the part into the hold store and copies nothing; a hold that must copy instead,
        # across volumes, checks its own room first. Where the vault keeps an upload floor, the later save checks
        # the room for the vault's copy; on a Cloud cell `require_commit_room` fences its copies instead.
        return 0
    if target.get("lane") == "source" and not target.get("filename"):
        # A ticket that names no file cannot say whether its name will pool, and the suffix of no name is refused:
        # count it as pooled wherever the vault pools named originals.
        pooled = original_pool.enabled(vault_root)
    elif target.get("lane") == "source":
        pooled = add.pools_named_original(vault_root, f"artifact{add.source_artifact_suffix(target['filename'])}")
    else:
        pooled = preserve.pools_evidence_original(vault_root, target["filename"])
    if pooled:
        return 2
    # Without a trustworthy generation, the workspace and final publication both copy.
    return 1 if vault.STAT_GENERATION_TRUSTED else 3


class Patch:
    """One part being appended: holds the session's writer lock until `close`."""

    def __init__(self, session: Session, offset: int, declared: int | None) -> None:
        if session.record["state"] != RECEIVING:
            raise SessionError("UPLOAD_SESSION_CLOSED", "this upload has all its bytes", 409)
        if declared is not None and declared > MAX_PATCH_BYTES:
            raise SessionError("TOO_LARGE", f"one request carries at most {MAX_PATCH_BYTES:,} bytes", 413)
        if declared is not None and offset + declared > session.length:
            raise SessionError("INVALID_UPLOAD", "the part runs past `Upload-Length`", 400)
        self.session = session
        self._lock = _session_lock(session.store, session.id, timeout=_LOCK_WAIT_SECONDS)
        try:
            self._lock.acquire()
        except Timeout as exc:
            raise SessionError("UPLOAD_SESSION_BUSY", "a part of this upload is still being written", 409) from exc
        self._running = _running(session.id)
        try:
            # Re-read under the lock: an earlier part may have ended or failed it.
            current = _read_record(session.store, session.id)
            if current is None or current.get("state") != RECEIVING or _expired(current, _now()):
                raise SessionError("UPLOAD_SESSION_CLOSED", "this upload has all its bytes", 409)
            session.record = current
            if delegated_source(session.id):
                _reconcile_source_part(session)
                if session.record["state"] == VERIFYING:
                    raise SessionError("UPLOAD_SESSION_CLOSED", "this upload has all its bytes", 409)
            size = session.offset()
            if offset != size:
                raise SessionError("UPLOAD_OFFSET_MISMATCH", f"the server holds {size} bytes", 409)
            if self._running.size != size or self._running.digest is None:
                # After a restart: one pass over the bytes already held.
                digest = hashlib.sha256()
                with session.part.open("rb") as source:
                    while chunk := source.read(_CHUNK):
                        digest.update(chunk)
                self._running.size, self._running.digest = size, digest
            self._sink = session.part.open("ab")
        except BaseException:
            self._lock.release()
            raise
        self.offset = offset
        self.written = 0

    def write(self, chunk: bytes) -> None:
        if self.written + len(chunk) > MAX_PATCH_BYTES:
            raise SessionError("TOO_LARGE", f"one request carries at most {MAX_PATCH_BYTES:,} bytes", 413)
        if self.offset + self.written + len(chunk) > self.session.length:
            raise SessionError("INVALID_UPLOAD", "the part runs past `Upload-Length`", 400)
        vault = self.session.vault_root
        offset = self.offset + self.written
        same_volume = vault is not None and self.session.store.stat().st_dev == vault.stat().st_dev
        reserve = (vault is not None and offset + len(chunk) == self.session.length
                   and media_capacity.managed_allocations(vault))
        copies = commit_copy_count(vault, self.session.record["target"]) if reserve and vault is not None else 0
        if vault is not None and (same_volume or copies):
            with media_capacity.commit_credit(self.session.id), _vault_upload_room(vault, reserve=bool(copies)) as room:
                if room is not None:
                    incoming = len(chunk) if same_volume else 0
                    if copies:
                        room.reserve_commit(self.session.length, copies, incoming=incoming, offset=offset)
                    else:
                        room.require(incoming, offset=offset, upload_size=self.session.length)
                self._sink.write(chunk)
                if same_volume:
                    # The next allocator must see these bytes in the volume's free-space accounting.
                    self._sink.flush()
        else:
            self._sink.write(chunk)
        self._running.digest.update(chunk)
        self.written += len(chunk)
        self._running.size = self.offset + self.written

    def close(self) -> tuple[int, bool]:
        """Make the received bytes durable; return the new offset and whether it is complete."""
        try:
            with self._sink:
                self._sink.flush()
                os.fsync(self._sink.fileno())
            record = dict(self.session.record)
            offset = self.offset + self.written
            complete = offset == self.session.length
            if self.written:
                record["expires"] = _now() + TTL_SECONDS
                if delegated_source(self.session.id):
                    record["durable_offset"] = offset
            if complete:
                record["state"] = VERIFYING
            if self.written or complete:
                _write_record(self.session.store, record)
            self.session.record = record
            return offset, complete
        finally:
            self._lock.release()


Committer = Callable[[Path, dict], dict]


def _fail(store: Path, record: dict, code: str, reason: str, vault_root: Path | None) -> None:
    # The status goes first: a reader who sees the session failed then finds it settled, and a stop between
    # the two writes leaves a live session that the sweep expires, not a status stuck at `arriving`.
    if record.get("arrival"):
        if code == "UPLOAD_CANCELLED":
            record["uncertain"] = record.get("uncertain") or record["state"] in (VERIFYING, COMMITTING)
        else:
            from . import upload_handoff

            receipt, uncertain = upload_handoff.settle_arrival(vault_root, record)
            if receipt is not None:
                _finish(store, {**record, "state": COMMITTED,
                                "receipt": upload_handoff.arrival_receipt(record, receipt)}, vault_root)
                return
            record["uncertain"] = uncertain
    else:
        _end_ticket_arrival(record, vault_root, state="refused", code=code, reason=reason)
    _finish(store, {**record, "state": FAILED, "code": code, "reason": reason}, vault_root)


def _ticket_key(record: dict) -> str | None:
    """The digest of the ticket that opened a session, which names its status record."""
    key = (record.get("source_handoff") or {}).get("ticket_sha256")
    return key if isinstance(key, str) else None


def _ticket_status_name(record: dict) -> str | None:
    """The status record's name, derived from the digest of the ticket that opened the session."""
    from . import upload_handoff

    return upload_handoff.status_name_of(_ticket_key(record))


def keep_status(vault_root: Path, record: dict) -> None:
    """Keep a bound ticket's status through an open session and the hold its commit makes."""
    from . import upload_handoff

    if record.get("state") in _LIVE and upload_handoff.bound_to_save(record["target"]):
        if (name := _ticket_status_name(record)) is not None:
            upload_handoff.extend_status(vault_root, name, float(record["expires"]) + held_uploads.HOLD_TTL_SECONDS)


def _end_ticket_arrival(record: dict, vault_root: Path | None, **outcome: str) -> None:
    """Settle the status of the ticket that opened a session which ends with nothing kept."""
    name = _ticket_status_name(record)
    if vault_root is None or name is None:
        return
    # The ticket's status store belongs to the handoff module, which builds on this one.
    from . import upload_handoff

    upload_handoff.end_arrival(vault_root, name, **outcome)


def _release_credit(vault_root: Path | None, session_id: str) -> None:
    if vault_root is None:
        return
    try:
        media_capacity.release_commit_credit(vault_root, session_id)
    except Exception:  # noqa: BLE001 - the terminal receipt survives and expiry can retire its credit again.
        log.warning("upload session credit cleanup will retry at expiry", exc_info=True)


def _commit(
    store: Path, session_id: str, committer: Committer, lock: FileLock | None,
    running: _Running, vault_root: Path | None, *, linked: bool = False, arrival: bool = False,
) -> None:
    try:
        _commit_locked(store, session_id, committer, running, vault_root, linked=linked)
    except SessionError:
        # A failed read under the worker's lock leaves the last durable state in charge.
        log.warning("upload session could not be read", exc_info=True)
    except OSError:
        if not arrival:
            raise
        # The timer resumes from the last durable state.
        log.warning("upload outcome could not be written", exc_info=True)
    finally:
        if lock is not None:  # Synchronous admission holds its lock through the reply snapshot.
            lock.release()
    _schedule_reattempt(store, session_id, committer, vault_root)


def _read_reattempt(store: Path, session_id: str) -> tuple[dict | None, float | None]:
    # A record in receipts already ended. Only the live record can own a timer.
    record = _read_record_at(store, session_id, strict=True)
    if record and (_expiry_timestamp(record) is None or "state" not in record):
        raise SessionError("UPLOAD_SESSION_UNREADABLE", "the upload session cannot be read right now", 503)
    if record and record.get("arrival"):
        if record["state"] in (FAILED, COMMITTED):
            return record, _retirement_deadline(record)
        if record["state"] in _COMMITTABLE:
            return record, _expiry_timestamp(record)
    if record and record["state"] == RETRYABLE:
        return record, _expiry_timestamp(record)
    return None, None


def _schedule_reattempt(store: Path, session_id: str, committer: Committer, vault_root: Path | None) -> None:
    """Retry an eligible park and retire any parked session at its expiry.

    A client that sent every byte has nothing more to send, and the vault's contention is the
    server's to wait out. One timer owns the next retry or expiry. A park that needs a new
    client decision still releases its bytes and reserved room when its session expires.
    """
    try:
        record, expiry = _read_reattempt(store, session_id)
        if expiry is None:
            return
    except SessionError:
        record, expiry = None, None
    with _RUNNING_LOCK:
        running = _RUNNING.get(session_id)
        if running is None:
            return
        if expiry is not None:
            running.reattempt_expiry = expiry
        wait = running.reattempt_wait
        retry = record is None or record.get("arrival") or retries_itself(record.get("code"))
        remaining = running.reattempt_expiry - _now() if running.reattempt_expiry is not None else None
        # After the deadline a failed read still needs a backed-off cleanup attempt.
        if remaining is not None and remaining > 0:
            wait = min(wait, remaining) if retry else remaining
        wake_at = time.monotonic() + wait
        if running.reattempt is not None:
            if running.reattempt_at <= wake_at:
                return
            running.reattempt.cancel()
        if retry:
            running.reattempt_wait = min(running.reattempt_wait * 2, REATTEMPT_MAX_SECONDS)
        timer = threading.Timer(wait, lambda: _reattempt(store, session_id, committer, vault_root, timer))
        timer.name = f"upload-session-reattempt-{session_id[:8]}"
        timer.daemon = True
        running.reattempt = timer
        running.reattempt_at = wake_at
        timer.start()


def _reattempt(
    store: Path, session_id: str, committer: Committer, vault_root: Path | None, timer: threading.Timer,
) -> None:
    with _RUNNING_LOCK:
        running = _RUNNING.get(session_id)
        if running is None or running.reattempt is not timer:
            return
        running.reattempt = None
        running.reattempt_at = 0
    try:
        record, expiry = _read_reattempt(store, session_id)
    except SessionError:
        _schedule_reattempt(store, session_id, committer, vault_root)
        return
    if expiry is None:
        return
    now = _now()
    if expiry <= now or record["state"] in (FAILED, COMMITTED):
        from .cli_ops import OpError

        try:
            renewed = _expire(store, session_id, vault_root, now, strict=True)
        except Timeout:
            renewed = record
        except (OpError, OSError, SessionError, sqlite3.Error):
            log.warning("expired upload session cleanup will retry", exc_info=True)
            renewed = record
        if renewed is not None:
            _schedule_reattempt(store, session_id, committer, vault_root)
        return
    if not record.get("arrival") and not retries_itself(record.get("code")):
        _schedule_reattempt(store, session_id, committer, vault_root)
        return
    # An empty context: nothing of the request that began the session, its principal included,
    # reaches the commit, which binds the transfer principal itself.
    contextvars.Context().run(start_commit, Session(store, record, vault_root), committer)


def _commit_locked(store: Path, session_id: str, committer: Committer, running: _Running,
                   vault_root: Path | None, *, linked: bool = False) -> None:
    record = _read_record_at(store, session_id, strict=True)
    if record is None or record.get("state") not in _COMMITTABLE:
        return
    part = store / f"{session_id}.part"
    size = _part_size(part)
    if linked:  # This request just verified the same inode. A copy or restart must hash its own bytes.
        digest = record["sha256"]
    elif running.size == size and running.digest is not None:
        digest = running.digest.hexdigest()
    else:
        hasher = hashlib.sha256()
        with part.open("rb") as source:
            while chunk := source.read(_CHUNK):
                hasher.update(chunk)
        digest = hasher.hexdigest()
    if size != int(record["length"]) or not hmac.compare_digest(digest, record["sha256"]):
        _fail(store, record, "UPLOAD_SHA256_MISMATCH", "the bytes received do not match the declared SHA-256", vault_root)
        return
    if record.get("arrival") and _expired(record, _now()):
        _fail(store, record, "UPLOAD_SESSION_EXPIRED", "The waiting copy expired.", vault_root)
        return
    from .mutation_journal import retrying_park
    from .writer_lease import caller_holds_no_request_worker

    try:
        # A refusal with the code of the park this retry started from adds no row and no count.
        # The commit thread is not a request worker: it waits in line without a waiter slot.
        with retrying_park(running.parked), caller_holds_no_request_worker():
            receipt = committer(part, record)
    except CommitFailed as exc:
        if not exc.retryable:
            _fail(store, record, exc.code, exc.reason, vault_root)
            return
        code, reason, refusal = exc.code, exc.reason, exc
    except Exception as exc:  # noqa: BLE001 - the bytes are sound, so a retry may succeed
        log.exception("upload session commit failed")
        code, reason = "UPLOAD_COMMIT_FAILED", "the upload could not be preserved yet"
        refusal = exc
    else:
        _finish(store, {**record, "state": COMMITTED, "receipt": receipt}, vault_root)
        return
    if record.get("kept_as"):
        _retire(store, record, vault_root)
        return
    # The committer ran outside any request's dispatcher, so the park records itself. A poll retries a parked
    # session and parks it again for the same reason: that is one refusal, not a new one. A new process
    # starts without this memory, so it records one row for each park code.
    if running.parked != code:
        from .writer_lease import record_caller_refusal

        record_caller_refusal(refusal, tool="upload_session", code=code)
        running.parked = code
    _write_record(store, {**record, "state": RETRYABLE, "code": code, "reason": reason})
    if not record.get("arrival") and vault_root is not None and (name := _ticket_status_name(record)) is not None:
        from . import upload_handoff

        upload_handoff.wait_for_save(vault_root, name, code=code, reason=reason)


def _can_start(store: Path, record: dict) -> bool:
    if record.get("state") in _COMMITTABLE:
        return True
    if record.get("state") != RECEIVING or type(record.get("length")) is not int:
        return False
    part = store / f"{record['id']}.part"
    return _part_size(part) == record["length"]


def start_commit(session: Session, committer: Committer) -> None:
    """Admit one background commit after publishing its pending state.

    The thread runs in the starting request's context, as `/upload` runs its
    preserve. It is a daemon: a commit that a shutdown interrupts restarts the
    next time the session is read.
    """
    if not _can_start(session.store, session.record):
        return
    lock = _session_lock(session.store, session.id)
    try:
        try:
            lock.acquire(timeout=0)
        except Timeout:
            latest = _read_record(session.store, session.id)
            if latest is None or latest.get("state") != RETRYABLE:
                return
            # A failed worker can still hold its lock during cleanup; reuse the part wait budget.
            lock.acquire(timeout=_LOCK_WAIT_SECONDS)
    except (SessionError, Timeout):
        _schedule_reattempt(session.store, session.id, committer, session.vault_root)
        return
    try:
        record = _read_record_at(session.store, session.id, strict=True)
        if record is None or _expired(record, _now()) or not _can_start(session.store, record):
            lock.release()
            if record is not None and record.get("state") == RETRYABLE and _expired(record, _now()):
                # A reattempt that read the clock just before expiry hands the park back to its timer,
                # which releases the bytes and reserved room. Nothing else would until the expiry sweep.
                _schedule_reattempt(session.store, session.id, committer, session.vault_root)
            return
        if record["state"] == RECEIVING:
            # A stopped PATCH may leave the last bytes before it publishes the verifying record.
            if delegated_source(session.id):
                session.record = record
                try:
                    _reconcile_source_part(session)
                except SessionError:
                    lock.release()
                    return
                record = session.record
            else:
                record = {**record, "state": VERIFYING}
                _write_record(session.store, record)
                session.record = record
        # Report a failure found under the lock even when GET captured the preceding attempt.
        if record["state"] == RETRYABLE:
            session.record = record
        arrival = bool(record.get("arrival"))
        if not arrival:
            accepted = {**record, "state": COMMITTING}
            accepted.pop("code", None)
            accepted.pop("reason", None)
            _write_record(session.store, accepted)
        # Keep the request snapshot: a GET that observed a failed attempt still reports it once.
        context = contextvars.copy_context()
        running = _running(session.id)
        running.reattempt_expiry = _expiry_timestamp(record)
        threading.Thread(
            target=context.run,
            args=(_commit, session.store, session.id, committer, lock, running, session.vault_root),
            kwargs={"arrival": arrival},
            name=f"upload-session-commit-{session.id[:8]}",
            daemon=True,
        ).start()
    except SessionError:
        lock.release()
        _schedule_reattempt(session.store, session.id, committer, session.vault_root)
    except BaseException:
        lock.release()
        raise
