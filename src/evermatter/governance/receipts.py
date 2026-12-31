"""Per-machine, tamper-evident governance receipt chains.

The JSONL files are evidence.  The SQLite sidecar is deliberately only a local
anchor/cache used to detect a lost or divergent tail before another append.
"""

from __future__ import annotations

import atexit
import bisect
import errno
import hashlib
import hmac
import inspect
import json
import logging
import os
import re
import sqlite3
import stat
import sys
import threading
import time
import uuid
from array import array
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import (
    foreground_priority,
    held_fs,
    kbdir,
    memory_refs,
    mutation_lock,
    request_budget,
    reserved_paths,
)
from ..cli_ops import OpError
from ..mutation_lock import (
    VaultMutationCoordinator,
    _lock_file_in_place,
    _open_lock_handle,
    _open_secure_directory,
    _open_secure_file_at,
    _release_os_lock,
    _SecureDirectory,
    _try_os_lock,
    _windows_child_is_in_directory,
    _windows_close_handle,
    _windows_handle_identity,
    _windows_open_path,
)
from ..writer_lease import LeaseConfig
from . import store
from .policy import GOVERNANCE_DIRNAME, governance_root, is_conflict_copy

log = logging.getLogger(__name__)

SCHEMA = "receipt/v1"
GENESIS_HASH = "0" * 64
MAX_RECORD_BYTES = 64 * 1024
_TAIL_READ_BYTES = MAX_RECORD_BYTES
# Keep a foreground lifecycle recheck to the active part, at most sixteen maximum-size records in bytes.
_RECEIPT_PART_BYTES = 16 * MAX_RECORD_BYTES
# Detached Records can check a bounded namespace. An ordinary receipt can still verify longer history.
_DETACHED_EVIDENCE_ENTRY_LIMIT = 4096
MAX_OUTCOMES = 128
_MAX_IDENTIFIER_LENGTH = 256
_MAX_COUNT = 2**31 - 1
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
# Receipt evidence names encode a UTC month and optionally the first sequence in a numbered part.
_MONTH_FILE = re.compile(r"^([0-9]{4}-[0-9]{2})(?:\.([0-9]{19}))?\.jsonl$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
_EVENT_PAYLOAD_FIELDS = {
    ("disclosure", "recorded"): frozenset({"outcomes"}),
    ("credential_block", "recorded"): frozenset({"principal", "audience", "purpose", "command", "redaction_count", "count"}),
    ("token_mint", "recorded"): frozenset({"token_id_digest", "bounds_fingerprint", "causation_id"}),
    ("token_redeem", "recorded"): frozenset({"token_id_digest", "bounds_fingerprint", "causation_id"}),
    ("deletion", "recorded"): frozenset({
        "manifest_digest", "affected_refs", "content_hashes", "exact_state_digest", "causation_id",
    }),
    ("recovery", "recorded"): frozenset({
        "manifest_digest", "affected_refs", "content_hashes", "exact_state_digest", "causation_id",
    }),
    ("critical", "intent"): frozenset({
        "operation", "prior", "target", "affected_ids", "prepared",
        "parent_causation_id", "intent_id",
    }),
    ("critical", "committed"): frozenset({"causation_id", "outcome"}),
    ("critical", "aborted"): frozenset({"causation_id", "outcome"}),
}
_OUTCOME_FIELDS = frozenset({
    "ref", "content_hash", "size", "level", "decision", "redaction_count", "count",
    "representation",
    "principal", "audience", "purpose", "policy_fingerprint", "confirmation",
    "scope_ids", "scope_label_digests", "command",
    "release_grant_id", "release_dependency_digest",
    "membership_digest", "identity_manifest_digest", "principal_set_digest",
    "audience_set_digest", "purpose_set_digest", "policy_set_digest",
    "confirmation_set_digest", "scope_set_digest", "boundary_set_digest",
})
_STATE_RESOLVERS: dict[str, Callable[[Mapping[str, Any]], Any]] = {}
_RECEIPT_LOCK_TIMEOUT_SECONDS = 30.0
_RECEIPT_LOCAL_LOCKS: dict[Path, threading.RLock] = {}
_RECEIPT_LOCAL_LOCKS_GUARD = threading.Lock()
_RECEIPT_LOCK_HANDLES: set[Any] = set()
_RECEIPT_LOCK_DEPTH = threading.local()
_RECEIPT_CONNECTIONS_CONDITION = threading.Condition()
_RECEIPT_ACTIVE_CONNECTIONS = 0
_RECEIPT_CONNECTIONS_FORKING = False
_RECEIPT_CONNECTIONS_MAX = 32


def _is_windows() -> bool:
    """Keep platform selection local so tests never alter process-global state."""
    return os.name == "nt"


@dataclass
class _ReceiptConnectionEntry:
    connection: sqlite3.Connection
    state: tuple[int, int, int, int, int, str]
    users: int = 0


_RECEIPT_CONNECTIONS: OrderedDict[Path, _ReceiptConnectionEntry] = OrderedDict()


def _reset_receipt_locks_after_fork() -> None:
    global _RECEIPT_LOCAL_LOCKS, _RECEIPT_LOCAL_LOCKS_GUARD
    global _RECEIPT_LOCK_HANDLES, _RECEIPT_LOCK_DEPTH
    for handle in _RECEIPT_LOCK_HANDLES:
        try:
            handle.close()
        except OSError:
            pass
    _RECEIPT_LOCAL_LOCKS = {}
    _RECEIPT_LOCAL_LOCKS_GUARD = threading.Lock()
    _RECEIPT_LOCK_HANDLES = set()
    _RECEIPT_LOCK_DEPTH = threading.local()


def _prepare_receipt_connections_for_fork() -> None:
    global _RECEIPT_CONNECTIONS_FORKING
    _RECEIPT_CONNECTIONS_CONDITION.acquire()
    _RECEIPT_CONNECTIONS_FORKING = True
    while _RECEIPT_ACTIVE_CONNECTIONS:
        _RECEIPT_CONNECTIONS_CONDITION.wait()
    _close_receipt_connections_locked()


def _resume_receipt_connections_after_fork() -> None:
    global _RECEIPT_CONNECTIONS_FORKING
    _RECEIPT_CONNECTIONS_FORKING = False
    _RECEIPT_CONNECTIONS_CONDITION.notify_all()
    _RECEIPT_CONNECTIONS_CONDITION.release()


def _reset_receipt_connections_after_fork() -> None:
    global _RECEIPT_CONNECTIONS, _RECEIPT_CONNECTIONS_CONDITION
    global _RECEIPT_ACTIVE_CONNECTIONS
    global _RECEIPT_CONNECTIONS_FORKING
    _RECEIPT_CONNECTIONS = OrderedDict()
    _RECEIPT_CONNECTIONS_CONDITION = threading.Condition()
    _RECEIPT_ACTIVE_CONNECTIONS = 0
    _RECEIPT_CONNECTIONS_FORKING = False


def _close_receipt_connections_locked() -> None:
    for entry in tuple(_RECEIPT_CONNECTIONS.values()):
        try:
            entry.connection.close()
        except sqlite3.Error:
            pass
    _RECEIPT_CONNECTIONS.clear()


def _evict_idle_receipt_connections_locked() -> None:
    while len(_RECEIPT_CONNECTIONS) > _RECEIPT_CONNECTIONS_MAX:
        candidate = next(
            (
                (path, entry)
                for path, entry in _RECEIPT_CONNECTIONS.items()
                if entry.users == 0
            ),
            None,
        )
        if candidate is None:
            return
        path, entry = candidate
        _RECEIPT_CONNECTIONS.pop(path, None)
        try:
            entry.connection.close()
        except sqlite3.Error:
            pass


def _drop_receipt_connection_locked(path: Path, entry: _ReceiptConnectionEntry) -> None:
    """Uncache a stale entry; one still in use closes when its last user releases it."""
    if _RECEIPT_CONNECTIONS.get(path) is entry:
        _RECEIPT_CONNECTIONS.pop(path, None)
    if entry.users == 0:
        try:
            entry.connection.close()
        except sqlite3.Error:
            pass


def _close_receipt_connections() -> None:
    """Quiesce cached receipt handles before a managed vault replacement.

    Callers must first stop receipt-producing work. Hosted restore already runs
    outside the server lifetime and publishes only onto an absent/empty target;
    any future in-process replacement must invoke this hook before replacing
    the vault or ``.governance.sqlite``. SQLite cannot safely support a live
    main-file-only replacement while a WAL handle is open.
    """
    with _RECEIPT_CONNECTIONS_CONDITION:
        if _RECEIPT_ACTIVE_CONNECTIONS:
            raise ReceiptError("receipt connections are still in use")
        _close_receipt_connections_locked()


def _close_receipt_connections_at_exit() -> None:
    """Best-effort idle-handle cleanup without noisy shutdown exceptions."""
    if not _RECEIPT_CONNECTIONS_CONDITION.acquire(blocking=False):
        return
    try:
        for path, entry in tuple(_RECEIPT_CONNECTIONS.items()):
            if entry.users:
                continue
            _RECEIPT_CONNECTIONS.pop(path, None)
            try:
                entry.connection.close()
            except sqlite3.Error:
                pass
    finally:
        _RECEIPT_CONNECTIONS_CONDITION.release()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_receipt_locks_after_fork)
    os.register_at_fork(
        before=_prepare_receipt_connections_for_fork,
        after_in_parent=_resume_receipt_connections_after_fork,
        after_in_child=_reset_receipt_connections_after_fork,
    )
atexit.register(_close_receipt_connections_at_exit)


class ReceiptError(RuntimeError):
    """A receipt refusal that must fail a governed caller closed."""


def _canonical_json(value: Mapping[str, Any]) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ReceiptError("receipt payload is not canonical JSON") from exc


def _record_hash(record: Mapping[str, Any]) -> str:
    without_hash = {key: value for key, value in record.items() if key != "hash"}
    prev = str(without_hash.get("prev", GENESIS_HASH))
    if len(prev) != 64:
        raise ReceiptError("receipt prev hash is malformed")
    try:
        previous = bytes.fromhex(prev)
    except ValueError as exc:
        raise ReceiptError("receipt prev hash is malformed") from exc
    return hashlib.sha256(previous + _canonical_json(without_hash)).hexdigest()


def _events_root(vault_root: Path) -> Path:
    return governance_root(Path(vault_root)) / "events"


def _validated_events_root(vault_root: Path) -> Path:
    vault = Path(vault_root).expanduser().absolute()
    events_root = _events_root(vault)
    if not _is_windows():
        vault = vault.resolve()
        events_root = events_root.resolve()
    try:
        events_root.relative_to(vault)
    except ValueError as exc:
        raise ReceiptError("receipt events root escaped the vault") from exc
    return events_root


def _instance_dir(vault_root: Path, instance_id: str) -> Path:
    """Return a verified direct child of the in-vault receipt events root."""
    if not _hex32(instance_id):
        raise ReceiptError("receipt instance id is invalid")
    events_root = _validated_events_root(vault_root)
    candidate = events_root / instance_id
    try:
        entry = os.lstat(candidate)
    except FileNotFoundError:
        return candidate
    if stat.S_ISLNK(entry.st_mode) or not stat.S_ISDIR(entry.st_mode):
        raise ReceiptError("receipt instance path is not a real directory")
    return candidate


def _timestamp(timestamp: str) -> tuple[str, datetime]:
    if not isinstance(timestamp, str):
        raise ReceiptError("timestamp must be an RFC3339 UTC timestamp")
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReceiptError("timestamp must be an RFC3339 UTC timestamp") from exc
    if parsed.tzinfo is None:
        raise ReceiptError("timestamp must include a timezone")
    utc = parsed.astimezone(UTC)
    return utc.replace(microsecond=0).isoformat().replace("+00:00", "Z"), utc


def _month_path(vault_root: Path, instance_id: str, timestamp: str) -> Path:
    _normalized, parsed = _timestamp(timestamp)
    instance_dir = _instance_dir(vault_root, instance_id)
    return _validated_month_path(instance_dir, instance_dir / f"{parsed:%Y-%m}.jsonl")


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _instance_id(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT instance_id FROM receipt_instance WHERE singleton = 1").fetchone()
    if row is None:
        instance_id = uuid.uuid4().hex
        conn.execute("INSERT INTO receipt_instance (singleton, instance_id) VALUES (1, ?)", (instance_id,))
        conn.execute(
            "INSERT INTO receipts_head "
            "(instance_id, durable_seq, durable_hash, observed_seq, observed_hash, path, byte_offset) "
            "VALUES (?, 0, ?, 0, ?, '', 0)",
            (instance_id, GENESIS_HASH, GENESIS_HASH),
        )
        conn.commit()
        return instance_id
    instance_id = str(row[0])
    if not _hex32(instance_id):
        raise ReceiptError("receipt instance id is invalid")
    return instance_id


def _head(conn: sqlite3.Connection, instance_id: str) -> tuple[int, str, int, str, str, int]:
    try:
        row = conn.execute(
            "SELECT durable_seq, durable_hash, observed_seq, observed_hash, path, byte_offset "
            "FROM receipts_head WHERE instance_id = ?", (instance_id,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        raise ReceiptError("receipt locator columns are unavailable") from exc
    if row is None:
        conn.execute(
            "INSERT INTO receipts_head "
            "(instance_id, durable_seq, durable_hash, observed_seq, observed_hash, path, byte_offset) "
            "VALUES (?, 0, ?, 0, ?, '', 0)",
            (instance_id, GENESIS_HASH, GENESIS_HASH),
        )
        conn.commit()
        return 0, GENESIS_HASH, 0, GENESIS_HASH, "", 0
    return int(row[0]), str(row[1]), int(row[2]), str(row[3]), str(row[4]), int(row[5])


def _relative_locator(vault_root: Path, path: Path) -> str:
    root = Path(vault_root).resolve()
    try:
        return path.relative_to(root).as_posix()
    except ValueError as exc:
        raise ReceiptError("receipt locator escaped the vault") from exc


def _resolve_locator(vault_root: Path, instance_id: str, locator: str) -> Path:
    """The receipt file that ``locator`` names, in the folder that holds this instance now.

    A relayout moves the receipt files and leaves the head alone, so the locator may still spell that
    folder as the other layout does. The next durable append writes the current spelling.
    """
    if not locator or Path(locator).is_absolute():
        raise ReceiptError("receipt locator must be vault-relative")
    root = Path(vault_root).resolve()
    instance_dir = _instance_dir(root, instance_id)
    target = root / locator
    folder, _, name = locator.rpartition("/")
    other = kbdir.Layout.NESTED if kbdir.bound().layout is kbdir.Layout.ROOT else kbdir.Layout.ROOT
    if folder == kbdir.managed_join(f"{GOVERNANCE_DIRNAME}/events/{instance_id}", layout=other):
        target = instance_dir / name
    if target.parent != instance_dir or not _valid_month_name(target.name):
        raise ReceiptError("receipt locator escaped its instance directory")
    return target


def _durable_locator_matches(
    vault_root: Path,
    instance_id: str,
    durable_seq: int,
    durable_hash: str,
    locator: str,
    byte_offset: int,
) -> bool:
    if durable_seq == 0:
        return durable_hash == GENESIS_HASH and locator == "" and byte_offset == 0
    try:
        path = _resolve_locator(vault_root, instance_id, locator)
        if byte_offset < 0:
            return False
        with _open_month_fd(_instance_dir(vault_root, instance_id), path.name) as fd:
            source = os.fdopen(fd, "rb", closefd=False)
            try:
                source.seek(byte_offset)
                line = source.readline(MAX_RECORD_BYTES + 1)
            finally:
                source.close()
        if not line.endswith(b"\n") or len(line) > MAX_RECORD_BYTES:
            return False
        record = json.loads(line)
        return (
            isinstance(record, dict)
            and _envelope_error(record) is None
            and record["seq"] == durable_seq
            and record["hash"] == durable_hash
            and _record_hash(record) == durable_hash
            and _month_path(vault_root, instance_id, record["timestamp"]).stem == path.name[:7]
        )
    except (OSError, ValueError, json.JSONDecodeError, ReceiptError):
        return False


def _update_durable_head(
    conn: sqlite3.Connection,
    vault_root: Path,
    instance_id: str,
    record: Mapping[str, Any],
    path: Path,
    byte_offset: int,
) -> None:
    conn.execute(
        "UPDATE receipts_head SET durable_seq=?, durable_hash=?, observed_seq=?, observed_hash=?, "
        "path=?, byte_offset=? WHERE instance_id=?",
        (
            record["seq"],
            record["hash"],
            record["seq"],
            record["hash"],
            _relative_locator(vault_root, path),
            byte_offset,
            instance_id,
        ),
    )


def _validated_month_path(instance_dir: Path, candidate: Path) -> Path:
    if candidate.parent != instance_dir or not _valid_month_name(candidate.name):
        raise ReceiptError("receipt evidence path escaped its instance directory")
    return candidate


def _valid_month_name(name: str) -> bool:
    return _evidence_name_key(name) is not None


# A receipt month leaf name or its numbered continuation part, for other modules.
is_receipt_evidence_name = _valid_month_name


def _evidence_name_key(name: str) -> tuple[str, int] | None:
    match = _MONTH_FILE.fullmatch(name)
    if match is None:
        return None
    calendar, part = match.groups()
    year, month = calendar.split("-", 1)
    try:
        datetime(int(year), int(month), 1)
    except ValueError:
        return None
    if part is None:
        return calendar, 0
    sequence = int(part)
    return (calendar, sequence) if 0 < sequence <= (1 << 63) - 1 else None


def _after_month_enumeration(_instance_dir: Path, _name: str) -> None:
    """Test seam: runs after a month name is enumerated and before opening it."""


@contextmanager
def _open_windows_receipt_directory(
    path: Path, *, write: bool = False, expected_entry: os.stat_result | None = None
):
    """Retain a receipt directory without following any ancestor or leaf reparse point."""
    with ExitStack() as stack:
        try:
            expected = expected_entry or os.lstat(path)
            parent = stack.enter_context(_open_secure_directory(path.parent, create=False))
            handle = _windows_open_path(
                path,
                directory=True,
                access=0x40000000 if write else 0x00020080,  # GENERIC_WRITE / metadata only
                share=0x3,  # FILE_SHARE_READ | FILE_SHARE_WRITE; never FILE_SHARE_DELETE
            )
            stack.callback(_windows_close_handle, handle)
            if not _windows_child_is_in_directory(parent, handle):
                raise OSError("receipt directory escaped its retained parent")
            _windows_handle_identity(handle)
            if not os.path.samestat(expected, os.lstat(path)):
                raise ReceiptError("receipt instance path changed during open")
        except ReceiptError:
            raise
        except OSError as exc:
            raise ReceiptError("receipt durable directory could not be opened") from exc
        yield handle


@contextmanager
def _open_windows_month_fd(
    instance_dir: Path,
    name: str,
    *,
    write: bool,
    create: bool,
    expected_entry: os.stat_result,
):
    """Open one receipt child while retaining its native Windows parent handle."""
    flags = (os.O_WRONLY | os.O_APPEND) if write else os.O_RDONLY
    fd = -1
    try:
        with _open_windows_receipt_directory(instance_dir, expected_entry=expected_entry) as handle:
            directory = _SecureDirectory(
                instance_dir,
                windows_handles=[handle],
                close_windows_handle=lambda _handle: None,
            )
            while True:
                try:
                    fd = _open_secure_file_at(directory, name, flags)
                    break
                except FileNotFoundError:
                    if not create:
                        raise ReceiptError("receipt evidence path is missing") from None
                    try:
                        fd = _open_secure_file_at(
                            directory, name, flags | os.O_CREAT | os.O_EXCL, 0o600
                        )
                        break
                    except FileExistsError:
                        continue
                except OSError as exc:
                    raise ReceiptError("receipt evidence path could not be opened") from exc
            yield fd
    except ReceiptError:
        raise
    except OSError as exc:
        raise ReceiptError("receipt evidence path could not be opened") from exc
    finally:
        if fd >= 0:
            os.close(fd)


def _monthly_evidence_names(
    instance_dir: Path, *, checkpoint: Callable[[], None] | None = None,
) -> tuple[list[str], list[dict[str, str]]]:
    named: list[tuple[tuple[str, int], str]] = []
    issues: list[dict[str, str]] = []
    try:
        with os.scandir(instance_dir) as entries:
            for entry in entries:
                if checkpoint is not None:
                    checkpoint()
                candidate = Path(entry.name)
                if not (candidate.match("????-??.jsonl") or candidate.match("????-??.???????????????????.jsonl")):
                    continue
                key = _evidence_name_key(entry.name)
                if key is None:
                    issues.append({"code": "invalid_month_filename", "path": entry.path, "detail": "invalid receipt month or part"})
                else:
                    named.append((key, entry.name))
    except FileNotFoundError:
        return [], []
    return [name for _, name in sorted(named)], sorted(issues, key=lambda issue: issue["path"])


@contextmanager
def _open_month_fd(instance_dir: Path, name: str, *, write: bool = False, create: bool = False):
    """Open one direct-child evidence file without following its final entry.

    POSIX uses ``dir_fd`` plus ``O_NOFOLLOW``.  The stdlib fallback compares
    pre/post entry identity and descriptor metadata; it detects static and
    entry-swap attacks, but cannot provide POSIX openat equivalence on Windows.
    """
    _validated_month_path(instance_dir, instance_dir / name)
    try:
        instance_stat = os.lstat(instance_dir)
    except FileNotFoundError as exc:
        raise ReceiptError("receipt instance path disappeared during open") from exc
    if stat.S_ISLNK(instance_stat.st_mode) or not stat.S_ISDIR(instance_stat.st_mode):
        raise ReceiptError("receipt instance path is not a real directory")
    _after_month_enumeration(instance_dir, name)
    if _is_windows():
        try:
            with _open_windows_month_fd(
                instance_dir,
                name,
                write=write,
                create=create,
                expected_entry=instance_stat,
            ) as fd:
                yield fd
        except ReceiptError:
            raise
        except OSError as exc:
            raise ReceiptError("receipt evidence path I/O failed") from exc
        return
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    supports_dir_fd = nofollow and os.open in os.supports_dir_fd
    try:
        directory_fd = os.open(instance_dir, directory_flags | (nofollow if supports_dir_fd else 0))
    except OSError as exc:
        raise ReceiptError("receipt instance path could not be opened") from exc
    fd = -1
    try:
        if not stat.S_ISDIR(os.fstat(directory_fd).st_mode) or not os.path.samestat(instance_stat, os.fstat(directory_fd)):
            raise ReceiptError("receipt instance path changed during open")
        flags = (os.O_WRONLY | os.O_APPEND) if write else os.O_RDONLY
        while True:
            try:
                if supports_dir_fd:
                    fd = os.open(name, flags | nofollow, dir_fd=directory_fd)
                else:
                    candidate = instance_dir / name
                    entry = os.lstat(candidate)
                    if stat.S_ISLNK(entry.st_mode) or not stat.S_ISREG(entry.st_mode):
                        raise ReceiptError("receipt evidence path escaped its instance directory")
                    fd = os.open(candidate, flags)
                    if not os.path.samestat(entry, os.fstat(fd)):
                        raise ReceiptError("receipt evidence path changed during open")
                break
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise ReceiptError("receipt evidence path escaped its instance directory") from exc
                if not isinstance(exc, FileNotFoundError):
                    raise ReceiptError("receipt evidence path could not be opened") from exc
                if not create:
                    raise ReceiptError("receipt evidence path is missing") from exc
                try:
                    create_flags = flags | os.O_CREAT | os.O_EXCL
                    fd = os.open(
                        name if supports_dir_fd else instance_dir / name,
                        create_flags | (nofollow if supports_dir_fd else 0),
                        0o600,
                        **({"dir_fd": directory_fd} if supports_dir_fd else {}),
                    )
                    break
                except FileExistsError:
                    continue
                except OSError as exc:
                    raise ReceiptError("receipt evidence path could not be created") from exc
        try:
            final_stat = os.fstat(fd)
        except OSError as exc:
            raise ReceiptError("receipt evidence path could not be inspected") from exc
        if not stat.S_ISREG(final_stat.st_mode):
            raise ReceiptError("receipt evidence path is not a regular file")
        try:
            yield fd
        except ReceiptError:
            raise
        except OSError as exc:
            raise ReceiptError("receipt evidence path I/O failed") from exc
    finally:
        if fd >= 0:
            os.close(fd)
        os.close(directory_fd)


def _read_evidence_file(
    instance_dir: Path, name: str, *, checkpoint: Callable[[], None] | None = None,
    max_bytes: int | None = None, hasher: Any | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    records: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    path = instance_dir / name
    try:
        with _open_month_fd(instance_dir, name) as fd:
            source = os.fdopen(fd, "rb", closefd=False)
            try:
                offset = 0
                line_no = 0
                saw_data = False
                final_newline = True
                while True:
                    if checkpoint is not None:
                        checkpoint()
                    raw_line = source.readline(MAX_RECORD_BYTES + 1)
                    if not raw_line:
                        break
                    if hasher is not None:
                        hasher.update(raw_line)
                    saw_data = True
                    line_no += 1
                    line_offset = offset
                    offset += len(raw_line)
                    if max_bytes is not None and offset > max_bytes:
                        raise ReceiptError("receipt part grew while reading")
                    oversized = len(raw_line) > MAX_RECORD_BYTES
                    while oversized and not raw_line.endswith(b"\n"):
                        if checkpoint is not None:
                            checkpoint()
                        chunk = source.readline(8192)
                        if not chunk:
                            break
                        if hasher is not None:
                            hasher.update(chunk)
                        offset += len(chunk)
                        if max_bytes is not None and offset > max_bytes:
                            raise ReceiptError("receipt part grew while reading")
                        raw_line = chunk
                    if oversized:
                        issues.append({"code": "record_too_large", "path": str(path), "detail": f"line {line_no}"})
                        final_newline = raw_line.endswith(b"\n")
                        continue
                    final_newline = raw_line.endswith(b"\n")
                    line = raw_line[:-1] if final_newline else raw_line
                    if line.endswith(b"\r"):
                        line = line[:-1]
                    try:
                        value = json.loads(line)
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        issues.append({"code": "invalid_json", "path": str(path), "detail": f"line {line_no}: {exc}"})
                        continue
                    if not isinstance(value, dict):
                        issues.append({"code": "invalid_record", "path": str(path), "detail": f"line {line_no}"})
                        continue
                    value["_path"] = str(path)
                    value["_offset"] = line_offset
                    records.append(value)
                if saw_data and not final_newline:
                    issues.append({"code": "truncated_evidence", "path": str(path), "detail": "nonempty JSONL file is missing its final newline"})
            finally:
                source.close()
    except ReceiptError as exc:
        code = "evidence_path_escape" if "evidence path" in str(exc) else "read_error"
        issues.append({"code": code, "path": str(path), "detail": str(exc)})
    except OSError as exc:
        issues.append({"code": "read_error", "path": str(path), "detail": str(exc)})
    return records, issues


def _read_records(
    instance_dir: Path, *, checkpoint: Callable[[], None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    records: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    if not instance_dir.exists():
        return records, issues
    names, path_issues = _monthly_evidence_names(instance_dir, checkpoint=checkpoint)
    issues.extend(path_issues)
    for name in names:
        if checkpoint is not None:
            checkpoint()
        found, errors = _read_evidence_file(instance_dir, name, checkpoint=checkpoint)
        records.extend(found)
        issues.extend(errors)
    return records, issues


def _chain_state(
    instance_dir: Path, *, checkpoint: Callable[[], None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    records, issues = _read_records(instance_dir, checkpoint=checkpoint)
    return _verify_records(records, issues, checkpoint=checkpoint)


def _verify_records(
    records: list[dict[str, Any]], issues: list[dict[str, str]], *,
    expected_hash: str = GENESIS_HASH, expected_seq: int = 1,
    previous_month: str | None = None, checkpoint: Callable[[], None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    valid_records: list[dict[str, Any]] = []
    for record in records:
        if checkpoint is not None:
            checkpoint()
        path = str(record.pop("_path"))
        offset = int(record.pop("_offset"))
        month = Path(path).name[:7]
        try:
            _normalized, parsed = _timestamp(record.get("timestamp"))
            if f"{parsed:%Y-%m}" != month:
                issues.append({"code": "timestamp_month_mismatch", "path": path, "detail": "record timestamp does not match evidence month"})
        except ReceiptError:
            pass
        envelope_error = _envelope_error(record)
        if envelope_error is not None:
            issues.append({"code": "invalid_envelope", "path": path, "detail": envelope_error})
            continue
        if offset == 0:
            part = _evidence_name_key(Path(path).name)
            if part is not None and part[1] and record.get("seq") != part[1]:
                issues.append({"code": "invalid_part_start", "path": path, "detail": "part starts at a different sequence"})
        if previous_month is not None and month != previous_month and record.get("prev") != expected_hash:
            issues.append({"code": "broken_month_link", "path": path, "detail": "first record does not link to prior month"})
        if record.get("seq") != expected_seq:
            issues.append({"code": "sequence_break", "path": path, "detail": f"expected {expected_seq}"})
        if record.get("prev") != expected_hash:
            issues.append({"code": "broken_link", "path": path, "detail": "prev does not match prior hash"})
        try:
            actual_hash = _record_hash(record)
        except ReceiptError as exc:
            issues.append({"code": "invalid_canonical_record", "path": path, "detail": str(exc)})
            actual_hash = ""
        if record.get("hash") != actual_hash:
            issues.append({"code": "hash_mismatch", "path": path, "detail": "record hash differs"})
        expected_hash = str(record.get("hash", ""))
        expected_seq += 1
        previous_month = month
        record["_path"] = path
        record["_offset"] = offset
        valid_records.append(record)
    return valid_records, issues


_KEPT_FILES_MAX_BYTES = 64 * 1024 * 1024
# What a lifecycle marker must find in a critical intent.
_BOUND_INTENT_FIELDS = ("event_id", "operation", "prepared", "prior", "target", "affected_ids")
_BINDING_BYTES = hashlib.sha256().digest_size


def intent_binding(intent: Mapping[str, Any]) -> bytes:
    """One digest of the fields of a critical intent that bind a lifecycle marker."""
    bound = [intent.get(field) for field in _BOUND_INTENT_FIELDS]
    return hashlib.sha256(json.dumps(bound, separators=(",", ":")).encode("ascii")).digest()


def _names(record: Mapping[str, Any]) -> set[str]:
    """The values by which a lookup finds a record."""
    values = (record.get("event_id"), record.get("causation_id"), record.get("prepared"))
    return {value for value in values if value}


class _NamedLines:
    """Where the lines of one verified file start that carry an id or a prepared digest, packed.

    The values themselves are not kept: a lookup parses the lines that may carry its value and
    compares what they hold.
    """

    def __init__(self, records: Iterable[Mapping[str, Any]]):
        pairs = sorted((hash(value), record["_offset"]) for record in records for value in _names(record))
        self._hashes = array("q", [value for value, _ in pairs])
        self._offsets = array("Q", [offset for _, offset in pairs])
        self.size = sys.getsizeof(self._hashes) + sys.getsizeof(self._offsets)

    def offsets(self, values: Iterable[str]) -> list[int]:
        found: set[int] = set()
        for value in values:
            wanted = hash(value)
            at = bisect.bisect_left(self._hashes, wanted)
            while at < len(self._hashes) and self._hashes[at] == wanted:
                found.add(self._offsets[at])
                at += 1
        return sorted(found)


@dataclass(frozen=True)
class _ReceiptSegment:
    """What one verified evidence file leaves behind for the next reader of the same bytes.

    No record is kept, so a history takes some tens of bytes for each record.
    """

    digest: bytes
    last_seq: int
    last_hash: str
    last_month: str | None
    lines: _NamedLines | None = None
    # One binding for each critical intent: all that the marker reader takes.
    intents: bytes = b""
    size: int = 0
    # The file attributes under which the bytes last verified. Only the marker reader trusts them.
    signature: tuple[int, ...] | None = None


def _slot(instance_dir: Path, name: str, anchor: _ReceiptSegment) -> tuple:
    return instance_dir.name, name, anchor.last_seq, anchor.last_hash, anchor.last_month


_GENESIS_SEGMENT = _ReceiptSegment(b"", 0, GENESIS_HASH, None)


class _KeptFiles:
    """The evidence files that this process verified, bounded by memory.

    A slot is an instance, a file name and the chain end before the file; the segment in it names
    the digest of the bytes that verified. A walk never evicts a file of a history that is being
    walked. A history larger than the bound keeps what fits and reads the rest in full, instead of
    evicting each file just before the next walk wants it.
    """

    def __init__(self, max_bytes: int):
        self.max_bytes = max_bytes
        self.reset()

    def reset(self) -> None:
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple, tuple[str, _ReceiptSegment]] = OrderedDict()
        self._walking: Counter[str] = Counter()
        self.size = 0

    @contextmanager
    def walking(self, history: str) -> Iterator[None]:
        with self._lock:
            self._walking[history] += 1
        try:
            yield
        finally:
            with self._lock:
                self._walking[history] -= 1
                if not self._walking[history]:
                    del self._walking[history]

    def get(self, slot: tuple) -> _ReceiptSegment | None:
        with self._lock:
            entry = self._entries.get(slot)
            if entry is None:
                return None
            self._entries.move_to_end(slot)
            return entry[1]

    def keep(self, slot: tuple, history: str, segment: _ReceiptSegment) -> None:
        with self._lock:
            replaced = self._entries.pop(slot, None)
            if replaced is not None:
                self.size -= replaced[1].size
            excess = self.size + segment.size - self.max_bytes
            evicted = []
            for other, (owner, kept) in self._entries.items():
                if excess <= 0:
                    break
                if owner != history and owner not in self._walking:
                    evicted.append(other)
                    excess -= kept.size
            if excess > 0:
                return
            for other in evicted:
                self.size -= self._entries.pop(other)[1].size
            self._entries[slot] = history, segment
            self.size += segment.size

    def stamp(self, slot: tuple, digest: bytes, signature: tuple[int, ...]) -> None:
        """Note the attributes of the file whose bytes, with ``digest``, were just verified."""
        with self._lock:
            entry = self._entries.get(slot)
            if entry is not None and entry[1].digest == digest:
                self._entries[slot] = entry[0], replace(entry[1], signature=signature)


_KEPT_FILES = _KeptFiles(_KEPT_FILES_MAX_BYTES)
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_KEPT_FILES.reset)


def _detached(value: Any) -> Any:
    """A copy of one JSON value, so that a record held for later is not the caller's own."""
    if isinstance(value, dict):
        return {key: _detached(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_detached(item) for item in value]
    return value


def _records_if_unchanged(
    instance_dir: Path, name: str, digest: bytes, offsets: list[int], *,
    checkpoint: Callable[[], None] | None, max_bytes: int | None,
) -> list[dict[str, Any]] | None:
    """The records of the lines at ``offsets``, when the file's bytes still have ``digest``.

    None when the bytes differ or cannot be read within ``max_bytes``. The lines are parsed from the
    bytes that were hashed, never from a second read.
    """
    hasher = hashlib.sha256()
    chunks: list[bytes] = []
    size = 0
    try:
        with _open_month_fd(instance_dir, name) as fd:
            while chunk := os.read(fd, _RECEIPT_PART_BYTES):
                size += len(chunk)
                if max_bytes is not None and size > max_bytes:
                    return None
                hasher.update(chunk)
                if offsets:
                    chunks.append(chunk)
                if checkpoint is not None:
                    checkpoint()
    except (ReceiptError, OSError):
        return None
    if hasher.digest() != digest:
        return None
    data = b"".join(chunks)
    return [{**json.loads(data[at:data.index(b"\n", at)]), "_offset": at} for at in offsets]


def _verified_segment(
    instance_dir: Path, name: str, anchor: _ReceiptSegment, *, wanted: set[str] | frozenset[str],
    checkpoint: Callable[[], None] | None = None, max_bytes: int | None = None,
    unchanged: tuple[int, ...] | None = None,
) -> tuple[_ReceiptSegment, list[dict[str, Any]]] | None:
    """Verify one evidence file that follows ``anchor``; None when it does not verify.

    Every call reads and hashes the file's bytes. Bytes that this process already verified after the
    same anchor are not verified again, and only the lines that may name a ``wanted`` value are
    parsed. A caller that passes ``unchanged``, the file's attributes now, and wants no record also
    skips the read when those are the ones under which the bytes verified. The returned records are
    the ones that carry a ``wanted`` value as event id, causation id or prepared digest. No one else
    holds them.
    """
    if checkpoint is not None:
        checkpoint()
    slot = _slot(instance_dir, name, anchor)
    kept = _KEPT_FILES.get(slot)
    if kept is not None:
        if not wanted and unchanged is not None and unchanged == kept.signature:
            return kept, []
        found = _records_if_unchanged(
            instance_dir, name, kept.digest, kept.lines.offsets(wanted),
            checkpoint=checkpoint, max_bytes=max_bytes,
        )
        if found is not None:
            return kept, [row for row in found if _names(row) & wanted]
    hasher = hashlib.sha256()
    records, faults = _read_evidence_file(
        instance_dir, name, checkpoint=checkpoint, max_bytes=max_bytes, hasher=hasher,
    )
    valid, faults = _verify_records(
        records, faults, expected_hash=anchor.last_hash, expected_seq=anchor.last_seq + 1,
        previous_month=anchor.last_month, checkpoint=checkpoint,
    )
    if faults or any(row["instance_id"] != instance_dir.name for row in valid):
        return None
    lines = _NamedLines(valid)
    intents = b"".join(
        intent_binding(row) for row in valid if row["event_type"] == "critical" and row["phase"] == "intent"
    )
    tail = valid[-1] if valid else None
    segment = _ReceiptSegment(
        hasher.digest(),
        int(tail["seq"]) if tail is not None else anchor.last_seq,
        str(tail["hash"]) if tail is not None else anchor.last_hash,
        name[:7] if tail is not None else anchor.last_month,
        lines,
        intents,
        lines.size + sys.getsizeof(intents) + sum(map(sys.getsizeof, slot)),
    )
    _KEPT_FILES.keep(slot, str(instance_dir.parent), segment)
    return segment, [row for row in valid if _names(row) & wanted]


def _receipt_file_signature(path: Path) -> tuple[int, int, int, int, int, int]:
    entry = path.lstat()
    if not stat.S_ISREG(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ReceiptError("receipt evidence path is unsafe")
    return entry.st_dev, entry.st_ino, entry.st_mode, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns


@dataclass(frozen=True)
class _Walk:
    records: list[dict[str, Any]]
    intents: bytes
    last_seq: int
    last_hash: str


def _walk_instance(
    vault_root: Path, instance_dir: Path, *, wanted: set[str] | frozenset[str] = frozenset(),
    checkpoint: Callable[[], None] | None = None, reuse_by_attributes: bool = False,
    retry_under_lock: bool = True,
) -> _Walk:
    """Verify one instance's chain and return the records that name a ``wanted`` value.

    The walk also returns the bindings of the chain's critical intents. With ``reuse_by_attributes``
    a closed file that kept its attributes is not read, except on Windows. Without
    ``retry_under_lock`` a first failure stands, so no closed file is parsed under the writer lock.
    """

    def scan(*, caller_holds_lock: bool) -> _Walk:
        names, issues = _monthly_evidence_names(instance_dir, checkpoint=checkpoint)
        if issues:
            raise ReceiptError("receipt chain requires reconciliation")
        anchor = _GENESIS_SEGMENT
        signatures: list[tuple[Path, tuple]] = []
        found: list[dict[str, Any]] = []
        intents: list[bytes] = []

        def take(name: str, *, closed: bool = False, max_bytes: int | None = None) -> None:
            nonlocal anchor
            if checkpoint is not None:
                checkpoint()
            path = instance_dir / name
            signature = _receipt_file_signature(path)
            if max_bytes is not None and signature[3] > max_bytes:
                raise ReceiptError("receipt part grew before verification")
            signatures.append((path, signature))
            # Windows reports the creation time as ctime, so there an edit can keep every attribute.
            by_attributes = closed and os.name != "nt"
            slot = _slot(instance_dir, name, anchor)
            verified = _verified_segment(
                instance_dir, name, anchor, wanted=wanted, checkpoint=checkpoint, max_bytes=max_bytes,
                unchanged=signature if by_attributes and reuse_by_attributes else None,
            )
            if verified is None or _receipt_file_signature(path) != signature:
                raise ReceiptError("receipt chain requires reconciliation")
            anchor, records = verified
            # Only after the attributes held across the read. A retry under the lock notes none.
            if by_attributes and not caller_holds_lock:
                _KEPT_FILES.stamp(slot, anchor.digest, signature)
            found.extend({**row, "_path": str(path)} for row in records)
            intents.append(anchor.intents)

        for name in names[:-1]:
            take(name, closed=True)
        bounded_tail = bool(names) and _receipt_file_signature(instance_dir / names[-1])[3] <= _RECEIPT_PART_BYTES
        # Never hold the writer lock while replaying an oversized legacy file or a closed archive.
        # On the retry pass the caller already holds the lock, so the tail stays byte-bounded:
        # a grown active part fails the max_bytes signature check before any long read.
        tail_bound = _RECEIPT_PART_BYTES if bounded_tail or caller_holds_lock else None
        with _receipt_lock(vault_root) if bounded_tail and not caller_holds_lock else nullcontext():
            if names:
                take(names[-1], max_bytes=tail_bound)
            for path, signature in signatures:
                if checkpoint is not None:
                    checkpoint()
                if _receipt_file_signature(path) != signature:
                    raise ReceiptError("receipt evidence changed while reading")
            latest, faults = _monthly_evidence_names(instance_dir, checkpoint=checkpoint)
            if faults or latest != names:
                raise ReceiptError("receipt evidence changed while reading")
        return _Walk(found, b"".join(intents), anchor.last_seq, anchor.last_hash)

    def attempt(*, caller_holds_lock: bool) -> _Walk:
        try:
            return scan(caller_holds_lock=caller_holds_lock)
        except OSError as exc:
            raise ReceiptError("receipt chain requires reconciliation") from exc

    with _KEPT_FILES.walking(str(instance_dir.parent)):
        try:
            return attempt(caller_holds_lock=False)
        except ReceiptError:
            if not retry_under_lock:
                raise
            try:
                names, _issues = _monthly_evidence_names(instance_dir, checkpoint=checkpoint)
                retry = bool(names) and _receipt_file_signature(instance_dir / names[-1])[3] <= _RECEIPT_PART_BYTES
            except (ReceiptError, OSError):
                retry = False
            if not retry:
                raise
        # A transient race with an in-flight append fails the optimistic pass outside the lock.
        # Retry once with every step under the writer lock; a second failure is genuine evidence.
        with _receipt_lock(vault_root):
            return attempt(caller_holds_lock=True)


def _validate_event(event_type: str, phase: str, payload: Mapping[str, Any]) -> None:
    allowed = _EVENT_PAYLOAD_FIELDS.get((event_type, phase))
    if allowed is None or set(payload) - allowed:
        raise ReceiptError("receipt payload has unregistered fields")
    if event_type == "disclosure":
        outcomes = payload.get("outcomes")
        if (
            not isinstance(outcomes, list)
            or len(outcomes) > MAX_OUTCOMES
            or any(not _valid_outcome(item) for item in outcomes)
        ):
            raise ReceiptError("disclosure receipts require registered content-free outcomes")
    if event_type in {"token_mint", "token_redeem"}:
        if set(payload) != {"token_id_digest", "bounds_fingerprint", "causation_id"}:
            raise ReceiptError("token receipts require all declared fields")
        if not _hex(payload["token_id_digest"]) or not _hex(payload["bounds_fingerprint"]) or not _opaque_causation_id(payload["causation_id"]):
            raise ReceiptError("token receipt fields are invalid")
    if event_type in {"deletion", "recovery"}:
        required = {
            "manifest_digest", "affected_refs", "content_hashes", "exact_state_digest", "causation_id",
        }
        if set(payload) != required:
            raise ReceiptError("lifecycle receipt requires all declared fields")
        if not _hex(payload["manifest_digest"]) or not _hex(payload["exact_state_digest"]):
            raise ReceiptError("lifecycle receipt digests are invalid")
        affected_refs = payload["affected_refs"]
        if not isinstance(affected_refs, list) or not affected_refs or len(affected_refs) > MAX_OUTCOMES:
            raise ReceiptError("lifecycle affected refs are invalid")
        content_hashes = payload["content_hashes"]
        if (
            not isinstance(content_hashes, list)
            or not content_hashes
            or len(content_hashes) > MAX_OUTCOMES
            or not all(_hex(value) for value in content_hashes)
            or len(content_hashes) != len(affected_refs)
        ):
            raise ReceiptError("lifecycle content hashes are invalid")
        if not _lifecycle_refs(affected_refs, content_hashes):
            raise ReceiptError("lifecycle affected refs are invalid")
        if not _opaque_causation_id(payload["causation_id"]):
            raise ReceiptError("lifecycle causation id is invalid")
    if event_type == "credential_block":
        if "count" not in payload or not _count(payload["count"]):
            raise ReceiptError("credential receipt requires a count")
        if "redaction_count" in payload and not _count(payload["redaction_count"]):
            raise ReceiptError("credential redaction count is invalid")
        for field in ("principal", "audience", "purpose", "command"):
            if field in payload and not _identifier_value(payload[field]):
                raise ReceiptError("credential identifier is invalid")
    if phase == "intent":
        if not {"operation", "prior", "target"} <= set(payload):
            raise ReceiptError("critical intent requires operation, prior, and target")
        if not _identifier_value(payload["operation"]) or not _hex(payload["prior"]) or not _hex(payload["target"]):
            raise ReceiptError("critical intent fingerprints must be registered digests")
        if "prepared" in payload and not _hex(payload["prepared"]):
            raise ReceiptError("critical prepared fingerprint is invalid")
        if "affected_ids" in payload and not _identifiers(payload["affected_ids"]):
            raise ReceiptError("critical affected ids are invalid")
        if "parent_causation_id" in payload and not _opaque_causation_id(
            payload["parent_causation_id"]
        ):
            raise ReceiptError("critical parent causation id is invalid")
        if "intent_id" in payload and not _identifier_value(payload["intent_id"]):
            raise ReceiptError("critical child intent id is invalid")
    if phase in {"committed", "aborted"}:
        if not _opaque_causation_id(payload.get("causation_id")):
            raise ReceiptError("critical terminal causation id is invalid")
        if "outcome" in payload and not _identifier_value(payload["outcome"]):
            raise ReceiptError("critical outcome is invalid")
    try:
        _canonical_json(payload)
    except ReceiptError:
        raise


def _hex(value: Any) -> bool:
    return isinstance(value, str) and _HEX64.fullmatch(value) is not None


def _hex32(value: Any) -> bool:
    return isinstance(value, str) and _HEX32.fullmatch(value) is not None


def _opaque_causation_id(value: Any) -> bool:
    return _hex32(value) or _hex(value)


def _canonical_memory_ref(value: Any) -> bool:
    return memory_refs.is_canonical_ref(value)


def _canonical_memory_or_unit_ref(value: Any) -> bool:
    if _canonical_memory_ref(value):
        return True
    if not isinstance(value, str):
        return False
    parent, marker, fragment = value.partition("#")
    from .. import semantic_units

    return bool(
        marker
        and memory_refs.is_canonical_ref(parent)
        and (
            semantic_units._ANCHOR_RE.fullmatch(f"^{fragment}")  # noqa: SLF001
            or re.fullmatch(r"unit-[0-9a-f]{64}", fragment)
        )
    )


def _valid_event_id(event_type: str, phase: str, event_id: Any) -> bool:
    if event_type != "critical":
        return _hex32(event_id)
    if phase == "intent":
        return _hex(event_id)
    if phase in {"committed", "aborted"}:
        return isinstance(event_id, str) and event_id == f"{event_id[:64]}:{phase}" and _hex(event_id[:64])
    return False


def _identifier_value(value: Any) -> bool:
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _MAX_COUNT


def _identifiers(value: Any) -> bool:
    return isinstance(value, list) and len(value) <= MAX_OUTCOMES and all(_identifier_value(item) for item in value)


def _lifecycle_refs(value: Any, content_hashes: list[Any]) -> bool:
    if not isinstance(value, list) or len(value) > MAX_OUTCOMES:
        return False
    for ref, content_hash in zip(value, content_hashes, strict=True):
        if _canonical_memory_ref(ref):
            continue
        if not isinstance(ref, str) or not ref.startswith("sha256:") or ref[7:] != content_hash or not _hex(ref[7:]):
            return False
    return True


def _valid_outcome(value: Any) -> bool:
    if not isinstance(value, Mapping) or set(value) - _OUTCOME_FIELDS:
        return False
    for key, item in value.items():
        if key == "ref" and not (
            _identifier_value(item) or _canonical_memory_or_unit_ref(item)
        ):
            return False
        if key in {
            "principal",
            "audience",
            "purpose",
            "command",
            "release_grant_id",
        } and not _identifier_value(item):
            return False
        if key in {
            "content_hash",
            "policy_fingerprint",
            "membership_digest",
            "identity_manifest_digest",
            "principal_set_digest",
            "audience_set_digest",
            "purpose_set_digest",
            "policy_set_digest",
            "confirmation_set_digest",
            "scope_set_digest",
            "boundary_set_digest",
            "release_dependency_digest",
        } and not _hex(item):
            return False
        if key in {"size", "redaction_count", "count"} and not _count(item):
            return False
        if key == "level" and (not _count(item) or item > 6):
            return False
        if key == "decision" and item not in {"released", "withheld", "blocked", "release_authorized"}:
            return False
        if key == "representation" and item not in {"page_body", "semantic_unit_span"}:
            return False
        if key == "confirmation" and item not in {"none", "requested", "confirmed", "not_required"}:
            return False
        if key in {"scope_ids"} and not _identifiers(item):
            return False
        if key == "scope_label_digests" and (not isinstance(item, list) or len(item) > MAX_OUTCOMES or not all(_hex(digest) for digest in item)):
            return False
    return True


def _envelope_error(record: Mapping[str, Any]) -> str | None:
    record = {key: value for key, value in record.items() if not key.startswith("_")}
    required = {"schema", "event_id", "event_type", "phase", "timestamp", "instance_id", "seq", "prev", "hash", "durable"}
    if required - set(record):
        return "missing common envelope fields"
    if (
        record.get("schema") != SCHEMA
        or not _valid_event_id(str(record.get("event_type")), str(record.get("phase")), record.get("event_id"))
    ):
        return "invalid common envelope fields"
    if not _hex32(record.get("instance_id")) or not isinstance(record.get("seq"), int) or isinstance(record.get("seq"), bool) or record["seq"] < 1:
        return "invalid common envelope fields"
    if not isinstance(record.get("prev"), str) or not isinstance(record.get("hash"), str) or not isinstance(record.get("durable"), bool):
        return "invalid common envelope fields"
    try:
        bytes.fromhex(record["prev"])
        bytes.fromhex(record["hash"])
        if len(record["prev"]) != 64 or len(record["hash"]) != 64:
            return "invalid hash fields"
        _timestamp(record["timestamp"])
        payload = {key: value for key, value in record.items() if key not in required}
        _validate_event(str(record.get("event_type")), str(record.get("phase")), payload)
    except (ReceiptError, TypeError, ValueError):
        return "invalid event schema"
    return None


def _tail(records: list[dict[str, Any]]) -> tuple[int, str]:
    if not records:
        return 0, GENESIS_HASH
    record = records[-1]
    if _envelope_error(record) is not None:
        return 0, GENESIS_HASH
    return record["seq"], record["hash"]


def _disclosure_checkpoint() -> request_budget.ReadCheckpoint | None:
    check = request_budget.current_checkpoint()
    return check if check is not None and check.bound_disclosure else None


def receipt_lock_identity(vault_root: Path) -> str:
    """The mutation-lock identity of one vault's receipt append lock."""
    return f"receipt:{Path(vault_root).resolve()}"


@contextmanager
def _receipt_lock(vault_root: Path, *, hold_deadline: float | None = None):
    """Lean process/thread append lock acquired before sidecar bootstrap.

    Receipt serialization needs one stable OS lock, not the mutation boundary's
    fsync'd holder-metadata protocol: the JSONL record and sidecar anchor carry
    the receipt's crash evidence themselves. The lock file remains under the
    machine writer-state root and keeps the same canonical identity/path as the
    former ``VaultMutationCoordinator.hold`` implementation.
    """
    check = _disclosure_checkpoint()
    if check is not None:
        check()
    state_root = LeaseConfig.from_env().state_dir
    try:
        mutation_lock.prepare_windows_private_state_root(state_root)
    except mutation_lock.WindowsRuntimeDaclError as exc:
        raise ReceiptError(str(exc)) from exc
    coordinator = VaultMutationCoordinator(
        state_root,
        receipt_lock_identity(vault_root),
    )
    lock_path = coordinator.lock_path
    with request_budget.checking(check), request_budget.locked(_RECEIPT_LOCAL_LOCKS_GUARD):
        local_lock = _RECEIPT_LOCAL_LOCKS.setdefault(lock_path, threading.RLock())
    deadline = time.monotonic() + _RECEIPT_LOCK_TIMEOUT_SECONDS
    if hold_deadline is not None:
        deadline = min(deadline, hold_deadline)
    if check is not None:
        deadline = min(deadline, check.budget.deadline)

    def timed_out():
        if check is not None:
            check()
        if hold_deadline is not None:
            raise RecoveryChanged("receipt lock busy during staged recovery")
        raise ReceiptError("receipt append lock timed out")

    if not local_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
        timed_out()
    depths = getattr(_RECEIPT_LOCK_DEPTH, "depths", None)
    if depths is None:
        depths = {}
        _RECEIPT_LOCK_DEPTH.depths = depths
    if depths.get(lock_path, 0):
        depths[lock_path] += 1
        try:
            if check is not None:
                check()
            yield
        finally:
            depths[lock_path] -= 1
            local_lock.release()
        return
    handle = None
    locked = last_try = False
    try:
        try:
            while not locked:
                handle = _open_lock_handle(lock_path)
                with request_budget.checking(check), request_budget.locked(_RECEIPT_LOCAL_LOCKS_GUARD):
                    _RECEIPT_LOCK_HANDLES.add(handle)
                while not _try_os_lock(handle):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out()
                    time.sleep(min(0.01, remaining))
                # A sweep can remove the idle file between the open and the lock (`mutation_lock_sweep`).
                locked = _lock_file_in_place(handle, lock_path, refresh=True)
                if not locked:
                    with _RECEIPT_LOCAL_LOCKS_GUARD:
                        _RECEIPT_LOCK_HANDLES.discard(handle)
                    handle.close()
                    # The new file gets one try after the deadline: nobody was seen to hold the lock.
                    if deadline - time.monotonic() <= 0:
                        if last_try:
                            timed_out()
                        last_try = True
        except OSError as exc:
            # Name the OS failure. Eight concurrent first-users on a Windows CI
            # shard produced this, and "unavailable" alone cannot say whether it
            # was a sharing violation on the lock file, a missing parent, or a
            # permission problem -- three different bugs with three different
            # fixes. `from exc` keeps the chain for a local traceback, but the
            # message is all that survives into a subprocess result or a CI
            # summary, which is exactly where this one was seen.
            raise ReceiptError(
                f"receipt append lock is unavailable at {lock_path}: "
                f"{exc.__class__.__name__}: {exc}"
            ) from exc
        depths[lock_path] = 1
        if check is not None:
            check()
        yield
    finally:
        if handle is not None:
            if locked:
                try:
                    _release_os_lock(handle)
                except OSError:
                    pass
            with _RECEIPT_LOCAL_LOCKS_GUARD:
                _RECEIPT_LOCK_HANDLES.discard(handle)
            try:
                handle.close()
            except OSError:
                pass
        depths.pop(lock_path, None)
        local_lock.release()


@contextmanager
def _receipt_sqlite_timeout(
    connection: sqlite3.Connection, check: request_budget.ReadCheckpoint | None,
):
    if check is None:
        yield
        return
    (timeout_ms,) = connection.execute("PRAGMA busy_timeout").fetchone()
    connection.execute("PRAGMA busy_timeout=0")
    try:
        yield
    finally:
        connection.execute(f"PRAGMA busy_timeout={int(timeout_ms)}")


@contextmanager
def _receipt_connection(
    vault_root: Path, *, durable: bool = True, check: request_budget.ReadCheckpoint | None = None,
):
    """Yield a validated process-local writer while the receipt lock is held."""
    global _RECEIPT_ACTIVE_CONNECTIONS
    path = store.sidecar_path(Path(vault_root)).resolve()
    with request_budget.checking(check), request_budget.locked(_RECEIPT_CONNECTIONS_CONDITION):
        if check is not None and _RECEIPT_CONNECTIONS_FORKING:
            # Condition.wait reacquires the lock even after a timed wait.
            raise request_budget.ReadBudgetExhausted()
        while _RECEIPT_CONNECTIONS_FORKING:
            _RECEIPT_CONNECTIONS_CONDITION.wait()
        entry = _RECEIPT_CONNECTIONS.get(path)
        if entry is not None:
            try:
                path_stat = path.stat()
            except OSError as exc:
                raise ReceiptError("receipt sidecar disappeared while active") from exc
            identity = os.getpid(), int(path_stat.st_dev), int(path_stat.st_ino)
            if identity != entry.state[:3]:
                raise ReceiptError(
                    "receipt sidecar changed while active; quiesce before replacement"
                )
            try:
                with _receipt_sqlite_timeout(entry.connection, check):
                    current_state = store._connection_state(entry.connection, path)
            except (OSError, sqlite3.Error) as exc:
                if check is not None:
                    store._stop_contended_read(exc, check.budget.deadline)
                _drop_receipt_connection_locked(path, entry)
                entry = None
            else:
                # A connection opened in rollback mode is not reused, so the next open negotiates WAL again.
                if current_state != entry.state or not store.reusable_state(current_state):
                    _drop_receipt_connection_locked(path, entry)
                    entry = None
        if entry is None:
            connection = store.open_connection(
                Path(vault_root), check_same_thread=False, check=check,
            )
            try:
                with _receipt_sqlite_timeout(connection, check):
                    state = store._connection_state(connection, path)
            except BaseException as exc:
                connection.close()
                if check is not None and isinstance(exc, Exception):
                    store._stop_contended_read(exc, check.budget.deadline)
                raise
            entry = _ReceiptConnectionEntry(connection=connection, state=state)
            _RECEIPT_CONNECTIONS[path] = entry
        try:
            with _receipt_sqlite_timeout(entry.connection, check):
                entry.connection.execute(
                    "PRAGMA synchronous=FULL" if durable else "PRAGMA synchronous=NORMAL"
                )
        except sqlite3.Error as exc:
            if check is not None:
                store._stop_contended_read(exc, check.budget.deadline)
            raise
        entry.users += 1
        _RECEIPT_ACTIVE_CONNECTIONS += 1
        _RECEIPT_CONNECTIONS.move_to_end(path)
        _evict_idle_receipt_connections_locked()
    try:
        with _receipt_sqlite_timeout(entry.connection, check):
            yield entry.connection
            if check is not None and entry.connection.in_transaction:
                entry.connection.rollback()
    except BaseException:
        with _RECEIPT_CONNECTIONS_CONDITION:
            # This caller still counts as a user, so `finally` closes the connection once every user has released it.
            _drop_receipt_connection_locked(path, entry)
        raise
    finally:
        with _RECEIPT_CONNECTIONS_CONDITION:
            entry.users -= 1
            if entry.users == 0 and _RECEIPT_CONNECTIONS.get(path) is not entry:
                _drop_receipt_connection_locked(path, entry)
            _RECEIPT_ACTIVE_CONNECTIONS -= 1
            _evict_idle_receipt_connections_locked()
            _RECEIPT_CONNECTIONS_CONDITION.notify_all()


def _conflicted_evidence(instance_dir: Path, *, checkpoint: Callable[[], None] | None = None) -> bool:
    """Refuse to extend a chain that a sync tool has already forked.

    The policy walk prunes operational state, so a conflict copy in here is
    invisible to the compile-time conflict refusal — this is the only guard on
    the append path, and it uses the same filename test as that refusal.
    """
    if checkpoint is None:
        return any(is_conflict_copy(path.name) for path in instance_dir.parent.rglob("*"))
    pending = [instance_dir.parent]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    checkpoint()
                    if is_conflict_copy(entry.name):
                        return True
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
        except FileNotFoundError:
            continue
    return False


def _bounded_evidence_check(check: Callable[[], None]) -> Callable[[], None]:
    remaining = _DETACHED_EVIDENCE_ENTRY_LIMIT

    def charge() -> None:
        nonlocal remaining
        check()
        if remaining <= 0:
            raise ReceiptError("receipt evidence exceeds the detached read allowance")
        remaining -= 1

    return charge


def _crash_point(_point: str) -> None:
    """Narrow test seam for write-order crash probes."""


def _read_tail_record(instance_dir: Path, *, checkpoint: Callable[[], None] | None = None) -> dict[str, Any] | None:
    names, issues = _monthly_evidence_names(instance_dir, checkpoint=checkpoint)
    if issues:
        raise ReceiptError(issues[0]["detail"])
    for name in reversed(names):
        if checkpoint is not None:
            checkpoint()
        tail = _read_tail_at(instance_dir, name)
        if tail is not None:
            return tail
    return None


def _read_tail_at(instance_dir: Path, name: str) -> dict[str, Any] | None:
    path = instance_dir / name
    with _open_month_fd(instance_dir, name) as fd:
        source = os.fdopen(fd, "rb", closefd=False)
        try:
            source.seek(0, os.SEEK_END)
            size = source.tell()
            if size == 0:
                return None
            source.seek(-1, os.SEEK_END)
            if source.read(1) != b"\n":
                raise ReceiptError("receipt tail is missing its final newline")
            source.seek(max(0, size - _TAIL_READ_BYTES))
            chunk = source.read()
        finally:
            source.close()
    lines = [line for line in chunk.splitlines() if line]
    if not lines:
        return None
    try:
        record = json.loads(lines[-1])
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReceiptError("receipt tail is malformed") from exc
    if not isinstance(record, dict) or _envelope_error(record) is not None:
        raise ReceiptError("receipt tail has an invalid envelope")
    _normalized, parsed = _timestamp(record["timestamp"])
    if f"{parsed:%Y-%m}" != name[:7]:
        raise ReceiptError("receipt tail timestamp does not match its evidence month")
    if _record_hash(record) != record["hash"]:
        raise ReceiptError("receipt tail hash is invalid")
    record["_path"] = str(path)
    record["_offset"] = max(0, size - _TAIL_READ_BYTES) + chunk.rfind(lines[-1])
    return record


def _receipt_append_target(path: Path, *, sequence: int, bytes_to_append: int) -> Path:
    try:
        size = path.lstat().st_size
    except FileNotFoundError:
        return path
    if size + bytes_to_append <= _RECEIPT_PART_BYTES:
        return path
    return path.with_name(f"{path.name[:7]}.{sequence:019}.jsonl")


def _fsync_path(path: Path) -> None:
    with _open_month_fd(path.parent, path.name, write=_is_windows()) as fd:
        os.fsync(fd)


def _fsync_durable_prefix(instance_dir: Path, target: Path) -> None:
    target = _validated_month_path(instance_dir, target)
    names, issues = _monthly_evidence_names(instance_dir)
    if issues:
        raise ReceiptError(issues[0]["detail"])
    for name in names:
        _fsync_path(instance_dir / name)
        if name == target.name:
            return
    raise ReceiptError("receipt evidence path is missing")


def _fsync_directory(path: Path) -> None:
    """Fsync a real directory entry; unsupported directory fsync fails closed."""
    if _is_windows():
        try:
            mutation_lock._windows_flush_directory(path)
        except ReceiptError:
            raise
        except OSError as exc:
            raise ReceiptError("receipt durable directory fsync failed") from exc
        return
    try:
        entry = os.lstat(path)
        if stat.S_ISLNK(entry.st_mode) or not stat.S_ISDIR(entry.st_mode):
            raise ReceiptError("receipt durable directory is not a real directory")
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags | nofollow)
    except ReceiptError:
        raise
    except OSError as exc:
        raise ReceiptError("receipt durable directory could not be opened") from exc
    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode) or not os.path.samestat(entry, os.fstat(fd)):
            raise ReceiptError("receipt durable directory changed during open")
        os.fsync(fd)
    except OSError as exc:
        raise ReceiptError("receipt durable directory fsync failed") from exc
    finally:
        os.close(fd)


def _fsync_durable_directories(vault_root: Path, instance_dir: Path) -> None:
    """Persist receipt path entries through the existing managed root.

    Windows' portable stdlib does not offer an openat-style equivalent for this
    directory durability operation, so an unsupported directory fsync refuses
    the critical append rather than claiming a durable name.
    """
    governance = governance_root(Path(vault_root))
    if not _is_windows():
        governance = governance.resolve()
    directories = (instance_dir, instance_dir.parent, governance, governance.parent)
    for directory in dict.fromkeys(directories):
        _fsync_directory(directory)


@contextmanager
def _receipt_name_creation(vault_root: Path, path: Path, check: request_budget.ReadCheckpoint | None):
    """Keep a new receipt name within the KB identity generation proof."""
    if check is not None:
        check()
    try:
        path.lstat()
    except FileNotFoundError:
        deadline = None if check is None else check.budget.deadline
        # An instance creates its events and governance directories too; a refusal leaves each absent one absent.
        absent = [name for name in (path.parent.parent, path.parent, path) if not os.path.lexists(name)]
        with reserved_paths._owner_authority_scope("govern_memory"), ExitStack() as coordination:
            try:
                coordination.enter_context(reserved_paths._owner_name_change(
                    vault_root, "governance-tree", lambda: not any(map(os.path.lexists, absent)), deadline=deadline,
                ))
            except OpError as error:
                store._stop_contended_read(error, deadline)
                raise
            if check is not None:
                check()
            yield True
    else:
        yield False


def _publish_receipt_identity(vault_root: Path, path: Path, *, descriptor: int | None = None) -> None:
    """Record new receipt identities while their owner still holds the domain."""
    try:
        published = {}
        with held_fs.acquire(vault_root).require() as filesystem:
            if descriptor is None:
                # Creating an instance can also create the events and governance directories.
                for directory in (path.parent.parent, path.parent, path):
                    relative = _relative_locator(vault_root, directory)
                    with filesystem.parent(relative).require() as held:
                        published[relative] = held.identity
            else:
                relative = _relative_locator(vault_root, path)
                with filesystem.parent(Path(relative).parent.as_posix()).require() as parent:
                    with filesystem.file(parent, path.name, access="identity").require() as held:
                        if not os.path.samestat(os.fstat(descriptor), os.fstat(held.descriptor)):
                            raise ReceiptError("the receipt file changed before its identity was recorded")
                        published[relative] = held.identity
        reserved_paths._publish_owner_identity_delta(vault_root, "governance-tree", put=published, remove={})
    except (OSError, RuntimeError, held_fs.HeldFsError, ReceiptError) as error:
        raise ReceiptError("the receipt identity could not be recorded") from error


def _ensure_receipt_instance_directory(instance_dir: Path, *, create: bool) -> None:
    """Create the lexical receipt hierarchy only through retained secure handles."""
    try:
        if _is_windows():
            with _open_secure_directory(instance_dir, create=create):
                pass
        elif create:
            instance_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ReceiptError("receipt instance path is not a real directory") from exc


class RecoveryChanged(ReceiptError):
    """The service appended after the drain took its snapshot. Retry from a fresh sweep."""


def _directory_stamp(path: Path) -> tuple:
    entry = path.lstat()
    if not stat.S_ISDIR(entry.st_mode):
        raise ReceiptError("receipt directory is unsafe")
    return entry.st_dev, entry.st_ino, entry.st_mtime_ns, entry.st_ctime_ns


class RecoveryEvidence:
    """One sweep of staged pages. Only the active instance accepts new receipts.

    The guard may come from a different machine. Verify each chain independently, retaining
    only the receipts named by the markers. Name changes, a changed endpoint or a new head
    invalidate the prepared append. A retry leaves the page hidden.
    """

    def __init__(self, vault_root: Path, wanted: set[str]):
        self.root = vault_root
        self.wanted = wanted
        self.records: dict[str, list[dict[str, Any]]] = {}
        self.parts: dict[Path, tuple] = {}
        self.directories: dict[Path, tuple] = {}
        self.tail = (0, GENESIS_HASH)
        self.tip: Path | None = None
        self.ready = False
        self._deadline: float | None = None

    def _stamp(self, path: Path) -> tuple:
        if os.name != "nt":
            return _receipt_file_signature(path)
        # Windows stat reports creation time as ctime. The held file exposes native ChangeTime.
        with held_fs.acquire(self.root).require() as fs:
            with fs.parent(_relative_locator(self.root, path.parent)).require() as parent:
                with fs.file(parent, path.name, access="identity").require() as held:
                    version = held.version()
                    return version.identity, version.size, version.mtime_ns, version.change_time_ns

    def prepare(self) -> Iterator[bool]:
        instance_id = _read_sidecar_instance_id(self.root)
        if not instance_id:
            raise ReceiptError("missing receipt instance")
        self.directory = _instance_dir(self.root, instance_id)
        root = self.directory.parent
        self.directories[root] = _directory_stamp(root)
        # Visit the active tail last so a disclosure can proceed while older parts are read.
        peers = [_instance_dir(self.root, path.name) for path in root.iterdir()
                 if path.is_dir() and path != self.directory]
        with _KEPT_FILES.walking(str(root)):
            for directory in [*peers, self.directory]:
                self.directories[directory] = _directory_stamp(directory)
                names, issues = _monthly_evidence_names(directory)
                if issues:
                    raise ReceiptError("receipt evidence requires reconciliation")
                anchor = _GENESIS_SEGMENT
                for name in names:
                    path = directory / name
                    signature = self._stamp(path)
                    verified = _verified_segment(directory, name, anchor, wanted=self.wanted)
                    if verified is not None and directory == self.directory:
                        _fsync_path(path)
                    if self._stamp(path) != signature:
                        raise RecoveryChanged("receipt evidence changed while reading")
                    if verified is None:
                        raise ReceiptError("receipt chain requires reconciliation")
                    segment, rows = verified
                    self.parts[path] = signature
                    for row in rows:
                        self._remember(row, path)
                    if segment.last_seq != anchor.last_seq and directory == self.directory:
                        self.tip = path
                        self.tail = segment.last_seq, segment.last_hash
                    anchor = segment
                    del rows
                    if directory != self.directory or name != names[-1]:
                        yield True

        # Only the drain enumerates the namespace. The writer compares existing paths by name.
        if _conflicted_evidence(self.directory):
            raise ReceiptError("conflicted receipt evidence must be resolved")
        self.ready = True

    def _remember(self, row: Mapping[str, Any], path: Path) -> None:
        for key in {row["event_id"], row.get("causation_id")}:
            if key in self.wanted:
                self.records.setdefault(key, []).append({**_detached(row), "_path": str(path)})

    @contextmanager
    def hold(self, deadline: float) -> Iterator[None]:
        with _receipt_lock(self.root, hold_deadline=deadline):
            self._deadline = deadline
            try:
                yield
            finally:
                self._deadline = None

    def _check_budget(self, *, bounded: bool = True) -> None:
        if self._deadline is None or (bounded and time.monotonic() >= self._deadline):
            raise ReceiptError("receipt check exhausted the store hold; a persistent delay needs reconciliation")

    def verify_prefix(self, *, bounded: bool = True) -> None:
        """Compare every prepared part and directory with its stamp; refuse a change.

        ``bounded=False`` still requires the hold but ignores its deadline. The check between a
        recovery record and its terminal takes it: the pair settles one page, which may overrun the
        hold, and a deadline there would strand the record that the drain then skips.
        """
        if not self.ready or self.tip is None:
            raise ReceiptError("recovery requires a verified active instance")
        # A local edit between pages need not touch the tip or take the receipt lock.
        for path, stamp in self.parts.items():
            self._check_budget(bounded=bounded)
            if self._stamp(path) != stamp:
                raise RecoveryChanged("receipt evidence changed since verification")
        for path, stamp in self.directories.items():
            self._check_budget(bounded=bounded)
            if _directory_stamp(path) != stamp:
                raise RecoveryChanged("receipt namespace changed since verification")
        self._check_budget(bounded=bounded)

    def read_tail(self, directory: Path) -> dict[str, Any] | None:
        if not self.ready or directory != self.directory or self.tip is None:
            raise ReceiptError("receipt proof does not cover this instance")
        if self._stamp(self.tip) != self.parts[self.tip]:
            raise RecoveryChanged("receipt tail changed since verification")
        return _read_tail_at(directory, self.tip.name)

    def check(self, directory: Path, key: str) -> list[dict[str, Any]]:
        if not self.ready or directory != self.directory or key not in self.wanted:
            raise ReceiptError("receipt proof does not cover this operation")
        return [r for r in self.records.get(key, []) if r["instance_id"] == directory.name]

    def appended(self, path: Path, row: dict[str, Any]) -> None:
        self.tip = path
        self.tail = row["seq"], row["hash"]
        if path not in self.parts:
            # Adopt the new stamp only when rotation added exactly this part. A conflict copy or another
            # name that arrived meanwhile keeps the old stamp, so the next verify_prefix refuses.
            stamp = _directory_stamp(self.directory)
            names, issues = _monthly_evidence_names(self.directory)
            known = {p.name for p in self.parts if p.parent == self.directory} | {path.name}
            if (not issues and set(names) == known and not _conflicted_evidence(self.directory)
                    and _directory_stamp(self.directory) == stamp):
                self.directories[self.directory] = stamp
        self.parts[path] = self._stamp(path)
        self._remember(row, path)


def _matching_existing_event(
    vault_root: Path, instance_dir: Path, event_id: str, event_type: str, phase: str,
    payload: Mapping[str, Any], recovery: RecoveryEvidence | None = None,
) -> dict[str, Any] | None:
    if recovery is not None:
        records = recovery.check(instance_dir, event_id)
    # nosemgrep: ep-word-membership -- closed event types of the receipt schema that this module defines.
    elif event_type in ("critical", "deletion", "recovery"):
        # A state transition and its evidence are looked up by id alone, which a walk of the kept
        # files answers exactly. Every other type parses the whole chain.
        records = _walk_instance(vault_root, instance_dir, wanted={event_id}).records
    else:
        records, issues = _chain_state(instance_dir)
        if issues:
            raise ReceiptError("receipt chain requires reconciliation")
    matches = [record for record in records if record.get("event_id") == event_id]
    if not matches:
        return None
    record = matches[-1]
    existing_payload = {
        key: value
        for key, value in record.items()
        if key not in {
            "schema", "event_id", "event_type", "phase", "timestamp", "instance_id", "seq",
            "prev", "hash", "durable", "_path", "_offset",
        }
    }
    if record.get("event_type") == event_type and record.get("phase") == phase and existing_payload == dict(payload):
        return record
    raise ReceiptError("event id already has a different receipt")


def _admit_disclosure_write(conn: sqlite3.Connection, check: request_budget.ReadCheckpoint) -> None:
    check()
    if not conn.in_transaction:
        try:
            # EXCLUSIVE is equivalent to IMMEDIATE in WAL and also secures
            # commit admission if the database uses a rollback journal.
            conn.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error as exc:
            store._stop_contended_read(exc, check.budget.deadline)
            raise
    check()


@contextmanager
def _admitted_receipt_writer(
    vault_root: Path, *, durable: bool, check: request_budget.ReadCheckpoint | None,
):
    """Yield the receipt connection under the receipt lock, with a bounded disclosure's write transaction begun.

    The bounded writer waits for no lock (`_receipt_sqlite_timeout`). A disclosure that a write's lock on the
    governance store keeps out tries again until its deadline, waiting between attempts outside the receipt lock, so
    no other receipt waits behind it (`store._attempts_outside_the_guard`). A read queued for the store thread makes
    one attempt, so it never holds that thread.
    """
    pause = store._LOCK_PAUSE_SECONDS[0]
    kept_out = False
    while True:
        try:
            with ExitStack() as attempt:
                attempt.enter_context(_receipt_lock(vault_root))
                conn = attempt.enter_context(_receipt_connection(vault_root, durable=durable, check=check))
                if check is not None:
                    _admit_disclosure_write(conn, check)
                admitted = attempt.pop_all()
        except store.GovernanceStoreBusy:
            if check is None or check.queued:
                raise
            kept_out = True
            time.sleep(max(0.0, min(pause, check.budget.deadline - time.monotonic())))
            if time.monotonic() >= check.budget.deadline:
                raise  # the lock outlasted the read: it reports the lock, never a deadline met mid-attempt
            pause = min(2 * pause, store._LOCK_PAUSE_SECONDS[1])
            continue
        except request_budget.ReadBudgetExhausted:
            if kept_out:
                # An attempt after the lock kept the read out met the deadline: the read answers the lock it waited for.
                raise store.GovernanceStoreBusy() from None
            raise
        with admitted:
            yield conn
        return


def append_event(
    vault_root: Path,
    *,
    event_type: str,
    payload: Mapping[str, Any],
    phase: str = "recorded",
    event_id: str | None = None,
    timestamp: str | None = None,
    critical: bool = False,
    admit: Callable[[], None] | None = None,
    admit_connection: Callable[[sqlite3.Connection], None] | None = None,
    on_commit: Callable[[], None] | None = None,
    bounded_evidence: bool = False,
    _recovery: RecoveryEvidence | None = None,
) -> dict[str, Any]:
    """Append one validated receipt, failing closed if its anchor is stale."""
    _validate_event(event_type, phase, payload)
    if event_id is not None and not _valid_event_id(event_type, phase, event_id):
        raise ReceiptError("receipt event id is not opaque for its event phase")
    if event_type == "critical" and event_id is None:
        raise ReceiptError("critical receipts require a deterministic event id")
    timestamp, _parsed = _timestamp(timestamp or _now())
    # These two event types are the final disclosure boundary.
    check = (
        _disclosure_checkpoint()
        if not critical and event_type in ("disclosure", "credential_block")
        else None
    )
    if admit_connection is not None and (check is None or admit is not None or event_type != "disclosure"):
        raise ValueError("a connection-bound disclosure requires its own bounded receipt admission")
    prepare_check = _bounded_evidence_check(check) if bounded_evidence and check is not None else check

    def admit_append(conn: sqlite3.Connection) -> None:
        if check is not None:
            check()
        if admit is not None:
            # The existing exclusive transaction reads the policy guard, including in rollback journal mode.
            with store.receipt_policy_guard(vault_root, conn):
                admit()
        elif admit_connection is not None:
            admit_connection(conn)
        if check is not None:
            # Both receipts share the cutoff. Only the page receipt can keep the caller waiting.
            check.begin_receipt_append(releases_result=event_type == "disclosure")

    with _admitted_receipt_writer(vault_root, durable=critical, check=check) as conn:
        instance_id = _instance_id(conn)
        if check is not None:
            _admit_disclosure_write(conn, check)
        instance_dir = _instance_dir(vault_root, instance_id)
        with _receipt_name_creation(vault_root, instance_dir, check) as create:
            _ensure_receipt_instance_directory(instance_dir, create=create)
            if create:
                _publish_receipt_identity(vault_root, instance_dir)
        instance_dir = _instance_dir(vault_root, instance_id)
        if _recovery is None and _conflicted_evidence(instance_dir, checkpoint=prepare_check):
            raise ReceiptError("conflicted receipt evidence must be resolved")
        (
            durable_seq,
            durable_hash,
            observed_seq,
            observed_hash,
            locator,
            durable_offset,
        ) = _head(conn, instance_id)
        if check is not None:
            # Bootstrap commits keep the instance recoverable if an
            # append crashes. Reacquire if bootstrap released the lock.
            _admit_disclosure_write(conn, check)
        eid = event_id or uuid.uuid4().hex
        tail = (_read_tail_record(instance_dir, checkpoint=prepare_check) if _recovery is None
                else _recovery.read_tail(instance_dir))
        actual_seq, actual_hash = (0, GENESIS_HASH) if tail is None else (tail["seq"], tail["hash"])
        if durable_seq > actual_seq or not _durable_locator_matches(
            vault_root,
            instance_id,
            durable_seq,
            durable_hash,
            locator,
            durable_offset,
        ):
            raise ReceiptError("durable receipt locator is missing or divergent")
        if _recovery is not None and (
            not critical or not event_id or _recovery.tail != (actual_seq, actual_hash)
            or _recovery.tail != (observed_seq, observed_hash)
        ):
            raise RecoveryChanged("recovery requires the verified receipt head")
        if (actual_seq, actual_hash) != (observed_seq, observed_hash):
            if (
                tail is not None
                and tail.get("event_id") == eid
                and tail.get("event_type") == event_type
                and tail.get("phase") == phase
                and int(tail["seq"]) == observed_seq + 1
                and tail.get("prev") == observed_hash
            ):
                admit_append(conn)
                if critical and tail.get("durable") is True:
                    tail_path = Path(tail["_path"])
                    _fsync_durable_prefix(instance_dir, tail_path)
                    _fsync_durable_directories(vault_root, instance_dir)
                    conn.execute(
                        "UPDATE receipts_head SET durable_seq=?, durable_hash=?, observed_seq=?, observed_hash=?, "
                        "path=?, byte_offset=? WHERE instance_id=?",
                        (
                            actual_seq,
                            actual_hash,
                            actual_seq,
                            actual_hash,
                            _relative_locator(vault_root, tail_path),
                            int(tail["_offset"]),
                            instance_id,
                        ),
                    )
                else:
                    conn.execute(
                        "UPDATE receipts_head SET observed_seq=?, observed_hash=? WHERE instance_id=?",
                        (actual_seq, actual_hash, instance_id),
                    )
                conn.commit()
                if on_commit is not None:
                    on_commit()
                return tail
            raise ReceiptError("receipt anchor is stale; reconcile before append")
        if event_id is not None and critical:
            existing = _matching_existing_event(
                vault_root, instance_dir, eid, event_type, phase, payload, _recovery,
            )
            if existing is not None:
                return existing
        path = _month_path(vault_root, instance_id, timestamp)
        if tail is not None:
            previous = Path(tail["_path"])
            if path.stem < previous.name[:7]:
                raise ReceiptError("backdated receipt month rotation is refused")
            if path.stem == previous.name[:7]:
                path = previous
        record: dict[str, Any] = {
            "schema": SCHEMA,
            "event_id": eid,
            "event_type": event_type,
            "phase": phase,
            "timestamp": timestamp,
            "instance_id": instance_id,
            "seq": actual_seq + 1,
            "prev": actual_hash,
            "durable": critical,
            **dict(payload),
        }
        record["hash"] = _record_hash(record)
        encoded = _canonical_json(record)
        if len(encoded) + 1 > MAX_RECORD_BYTES:
            raise ReceiptError("receipt record exceeds the bounded tail window")
        path = _receipt_append_target(path, sequence=actual_seq + 1, bytes_to_append=len(encoded) + 1)
        with ExitStack() as append:
            with _receipt_name_creation(vault_root, path, check) as create:
                fd = append.enter_context(_open_month_fd(instance_dir, path.name, write=True, create=create))
                if create:
                    _publish_receipt_identity(vault_root, path, descriptor=fd)
            output = os.fdopen(fd, "ab", closefd=False)
            try:
                offset = output.tell()
                if offset + len(encoded) + 1 > _RECEIPT_PART_BYTES:
                    raise ReceiptError("receipt part grew before the append")
                admit_append(conn)
                output.write(encoded + b"\n")
                _crash_point("after_jsonl_write")
                output.flush()
                _crash_point("after_jsonl_flush")
                if critical:
                    os.fsync(fd)
                    _crash_point("after_jsonl_fsync")
            finally:
                output.close()
        _crash_point("before_sidecar_commit")
        if critical:
            if _recovery is None:
                _fsync_durable_prefix(instance_dir, path)
            else:
                # The sweep synced the unchanged prefix. The append flushed the new bytes above.
                _recovery.appended(path, record)
            _fsync_durable_directories(vault_root, instance_dir)
            _update_durable_head(conn, vault_root, instance_id, record, path, offset)
        else:
            conn.execute(
                "UPDATE receipts_head SET observed_seq=?, observed_hash=? WHERE instance_id=?",
                (record["seq"], record["hash"], instance_id),
            )
        conn.commit()
        if on_commit is not None:
            on_commit()
        _crash_point("after_sidecar_commit")
        if event_type == "critical" and phase in {"committed", "aborted"}:
            _crash_point("after_terminal_append")
        return record


def critical_event_id(operation_identity: Any) -> str:
    """Return the stable id for one state-changing operation identity."""
    value = operation_identity if isinstance(operation_identity, Mapping) else {"operation": operation_identity}
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def label_digest(vault_root: Path, label: str) -> str:
    """Digest a human label with a machine-local secret, never the raw label."""
    return _local_receipt_mac(vault_root, "label_hmac", label.encode("utf-8"))


_HEADING_PREVIEW_SECRET = "heading_preview_hmac"
_RELOCATION_PREVIEW_SECRET = "relocation_preview_hmac"


def heading_preview_digest(vault_root: Path, binding: bytes) -> str:
    """Authenticate a heading review receipt with its own local vault key."""
    return _local_receipt_mac(vault_root, _HEADING_PREVIEW_SECRET, binding)


def heading_preview_matches(vault_root: Path, binding: bytes, digest: str) -> bool:
    """Check a previously issued heading receipt through the existing read-only sidecar."""
    check = request_budget.current_checkpoint()
    deadline = None if check is None else check.budget.deadline
    try:
        with closing(store.open_receipt_read_connection(vault_root, deadline=deadline)) as connection:
            row = connection.execute(
                "SELECT value FROM receipt_secrets WHERE name = ?", (_HEADING_PREVIEW_SECRET,),
            ).fetchone()
    except RuntimeError:
        # An unsupported store or an unavailable identity family cannot prove this optional receipt.
        return False
    return row is not None and hmac.compare_digest(
        hmac.new(bytes(row[0]), binding, hashlib.sha256).hexdigest().encode("ascii"), digest.encode("utf-8"),
    )


def _insert_receipt_secret(connection: sqlite3.Connection, name: str) -> None:
    connection.execute(
        "INSERT INTO receipt_secrets (name, value) VALUES (?, ?) ON CONFLICT(name) DO NOTHING",
        (name, os.urandom(32)),
    )
    connection.commit()


def _relocation_credentials(connection: sqlite3.Connection) -> tuple[bytes, str] | None:
    row = connection.execute(
        "SELECT value, (SELECT instance_id FROM receipt_instance WHERE singleton=1) "
        "FROM receipt_secrets WHERE name=?", (_RELOCATION_PREVIEW_SECRET,),
    ).fetchone()
    if row is None:
        return None
    key, instance_id = row
    if not isinstance(key, bytes) or len(key) != 32 or not _hex32(instance_id):
        raise ReceiptError("relocation preview signing identity is damaged")
    return key, instance_id


def relocation_preview_digest(vault_root: Path, binding: bytes, *, issue: bool) -> str | None:
    """Authenticate a relocation proof without waiting for the receipt writer once its key exists."""
    check = _disclosure_checkpoint()
    assert check is not None
    try:
        with closing(store.open_receipt_read_connection(vault_root, deadline=check.budget.deadline)) as connection:
            credentials = _relocation_credentials(connection)
    except FileNotFoundError:
        # A store being created also reports FileNotFoundError. Only an absent path permits initialization.
        try:
            store.sidecar_path(vault_root).lstat()
        except FileNotFoundError:
            credentials = None
        else:
            raise ReceiptError("receipt store is not ready") from None

    if credentials is None and issue:
        with _admitted_receipt_writer(vault_root, durable=True, check=check) as connection:
            credentials = _relocation_credentials(connection)
            if credentials is None:
                _instance_id(connection)
                # First-use instance creation commits its bootstrap transaction.
                _admit_disclosure_write(connection, check)
                _insert_receipt_secret(connection, _RELOCATION_PREVIEW_SECRET)
                credentials = _relocation_credentials(connection)
                if credentials is None:
                    raise ReceiptError("relocation preview signing key initialization failed")
    if credentials is None:
        return None
    key, instance_id = credentials
    return hmac.new(key, binding + b"\0" + instance_id.encode("ascii"), hashlib.sha256).hexdigest()


def _local_receipt_mac(vault_root: Path, name: str, message: bytes) -> str:
    check = _disclosure_checkpoint()
    with _receipt_lock(vault_root):
        with _receipt_connection(vault_root, check=check) as conn:
            try:
                row = conn.execute(
                    "SELECT value FROM receipt_secrets WHERE name = ?", (name,),
                ).fetchone()
                if row is None:
                    if check is not None:
                        _admit_disclosure_write(conn, check)
                    _insert_receipt_secret(conn, name)
                    row = conn.execute(
                        "SELECT value FROM receipt_secrets WHERE name = ?", (name,),
                    ).fetchone()
            except sqlite3.Error as exc:
                if check is not None:
                    store._stop_contended_read(exc, check.budget.deadline)
                raise
            if row is None:
                raise ReceiptError("receipt signing key initialization failed")
            secret = bytes(row[0])
            return hmac.new(secret, message, hashlib.sha256).hexdigest()


def begin_event(
    vault_root: Path,
    *,
    operation: str,
    prior: Any,
    target: Any,
    affected_ids: list[str] | tuple[str, ...] = (),
    event_id: str | None = None,
    prepared: Any | None = None,
    parent_causation_id: str | None = None,
    intent_id: str | None = None,
) -> dict[str, Any]:
    identity = {
        "operation": operation,
        "prior": prior,
        "prepared": prepared,
        "target": target,
        "affected_ids": list(affected_ids),
    }
    payload: dict[str, Any] = {"operation": operation, "prior": prior, "target": target, "affected_ids": list(affected_ids)}
    if prepared is not None:
        payload["prepared"] = prepared
    if parent_causation_id is not None:
        payload["parent_causation_id"] = parent_causation_id
    if intent_id is not None:
        payload["intent_id"] = intent_id
    return append_event(
        vault_root,
        event_type="critical",
        phase="intent",
        event_id=event_id or critical_event_id(identity),
        payload=payload,
        critical=True,
    )


@contextmanager
def exclusive_sequence(vault_root: Path, *, deadline: float | None = None):
    """Keep one reentrant receipt lock around an offline multi-effect protocol, or around a process's end.

    With ``deadline`` (``time.monotonic``) it raises ``ReceiptError`` when the lock is not free by then.
    """
    with _receipt_lock(vault_root, hold_deadline=deadline):
        yield


def terminal_event(
    vault_root: Path, event_id: str, *, phase: str, outcome: str | None = None,
    _recovery: RecoveryEvidence | None = None,
) -> dict[str, Any]:
    if phase not in {"committed", "aborted"}:
        raise ReceiptError("terminal phase must be committed or aborted")
    if not _hex(event_id):
        raise ReceiptError("critical terminal requires an opaque intent event id")
    with _receipt_lock(vault_root):
        with _receipt_connection(vault_root) as conn:
            instance_id = _instance_id(conn)
            directory = _instance_dir(vault_root, instance_id)
            if _recovery is None:
                walk = _walk_instance(vault_root, directory, wanted={event_id})
                records, chain_end = walk.records, (walk.last_seq, walk.last_hash)
            else:
                records = _recovery.check(directory, event_id)
            existing = [record for record in records if record.get("event_id") == event_id]
            terminals = [
                record
                for record in records
                if record.get("causation_id") == event_id
                and record.get("phase") in {"committed", "aborted"}
            ]
            if terminals:
                if _recovery is not None:
                    raise ReceiptError("interrupted recovery requires reconciliation")
                if len(terminals) != 1:
                    raise ReceiptError("critical event has multiple terminals")
                if terminals[0].get("phase") == phase:
                    intents = [record for record in existing if record.get("phase") == "intent"]
                    terminal = terminals[0]
                    expected_payload: dict[str, Any] = {"causation_id": event_id}
                    if outcome is not None:
                        expected_payload["outcome"] = outcome
                    terminal_payload = {
                        key: value
                        for key, value in terminal.items()
                        if key
                        not in {
                            "schema", "event_id", "event_type", "phase", "timestamp",
                            "instance_id", "seq", "prev", "hash", "durable", "_path", "_offset",
                        }
                    }
                    if (
                        len(intents) != 1
                        or terminal.get("event_id") != f"{event_id}:{phase}"
                        or terminal.get("durable") is not True
                        or terminal_payload != expected_payload
                        or terminal.get("seq") != intents[0].get("seq", 0) + 1
                        or (terminal["seq"], terminal["hash"]) != chain_end
                    ):
                        raise ReceiptError("critical terminal is not the exact durable adjacent endpoint")
                    # Re-enter append_event so its narrow tail-only critical
                    # repair fsyncs and advances a head that lost only this
                    # already-durable adjacent terminal.  It refuses any
                    # suffix, locator divergence, or non-adjacent evidence.
                    payload: dict[str, Any] = {"causation_id": event_id}
                    if outcome is not None:
                        payload["outcome"] = outcome
                    return append_event(
                        vault_root,
                        event_type="critical",
                        phase=phase,
                        event_id=f"{event_id}:{phase}",
                        payload=payload,
                        critical=True,
                    )
                raise ReceiptError("critical event already has a different terminal phase")
            if not any(record.get("phase") == "intent" for record in existing):
                raise ReceiptError("critical terminal requires an intent")
        payload: dict[str, Any] = {"causation_id": event_id}
        if outcome is not None:
            payload["outcome"] = outcome
        return append_event(
            vault_root,
            event_type="critical",
            phase=phase,
            event_id=f"{event_id}:{phase}",
            payload=payload,
            critical=True,
            _recovery=_recovery,
        )


def commit_event(vault_root: Path, event_id: str, *, outcome: str | None = None) -> dict[str, Any]:
    return terminal_event(vault_root, event_id, phase="committed", outcome=outcome)


def abort_event(vault_root: Path, event_id: str, *, outcome: str | None = None) -> dict[str, Any]:
    return terminal_event(vault_root, event_id, phase="aborted", outcome=outcome)


def _read_sidecar_head(
    vault_root: Path, instance_id: str
) -> tuple[int, str, int, str, str | None, int | None] | None:
    path = store.sidecar_path(Path(vault_root))
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            conn.execute("PRAGMA query_only=ON")
            columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(receipts_head)")}
            has_locator = {"path", "byte_offset"} <= columns
            selected = (
                "durable_seq, durable_hash, observed_seq, observed_hash, path, byte_offset"
                if has_locator
                else "durable_seq, durable_hash, observed_seq, observed_hash"
            )
            row = conn.execute(
                f"SELECT {selected} FROM receipts_head WHERE instance_id=?",
                (instance_id,),
            ).fetchone()
            if row is None:
                return None
            locator = str(row[4]) if has_locator else None
            offset = int(row[5]) if has_locator else None
            return int(row[0]), str(row[1]), int(row[2]), str(row[3]), locator, offset
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise ReceiptError(f"receipt sidecar read error: {exc}") from exc


def _read_sidecar_instance_id(vault_root: Path) -> str | None:
    path = store.sidecar_path(Path(vault_root))
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            conn.execute("PRAGMA query_only=ON")
            row = conn.execute(
                "SELECT instance_id FROM receipt_instance WHERE singleton=1"
            ).fetchone()
            return None if row is None else str(row[0])
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise ReceiptError(f"receipt sidecar read error: {exc}") from exc


def require_legacy_receipt_descendant(
    vault_root: Path,
    database: Path,
    anchor: Mapping[str, Any],
) -> dict[str, Any]:
    """Require the legacy active head to be a durable descendant of *anchor*.

    Rollback adoption deliberately permits old-v3 to append after the schema
    fence opens.  The only admissible legacy authority is therefore the active
    receipt chain whose D1 record is exactly the marker endpoint and whose
    current durable/observed head is the verified chain tail.
    """

    if set(anchor) != {"instance_id", "seq", "hash", "path", "byte_offset"}:
        raise ReceiptError("rollback receipt anchor has an invalid shape")
    instance_id = anchor.get("instance_id")
    sequence = anchor.get("seq")
    digest = anchor.get("hash")
    locator = anchor.get("path")
    offset = anchor.get("byte_offset")
    if (
        not _hex32(instance_id)
        or not isinstance(sequence, int)
        or isinstance(sequence, bool)
        or sequence < 1
        or not _hex(digest)
        or not isinstance(locator, str)
        or not locator
        or Path(locator).is_absolute()
        or not isinstance(offset, int)
        or isinstance(offset, bool)
        or offset < 0
    ):
        raise ReceiptError("rollback receipt anchor is invalid")

    path = Path(database)
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            connection.execute("PRAGMA query_only=ON")
            instance_rows = connection.execute(
                "SELECT instance_id FROM receipt_instance WHERE singleton=1"
            ).fetchall()
            if instance_rows != [(instance_id,)]:
                raise ReceiptError("legacy receipt instance does not match rollback anchor")
            rows = connection.execute(
                "SELECT durable_seq, durable_hash, observed_seq, observed_hash, path, byte_offset "
                "FROM receipts_head WHERE instance_id=?",
                (instance_id,),
            ).fetchall()
            if len(rows) != 1:
                raise ReceiptError("legacy receipt head is absent or ambiguous")
            durable_seq, durable_hash, observed_seq, observed_hash, head_path, head_offset = rows[0]
        finally:
            connection.close()
    except ReceiptError:
        raise
    except (OSError, sqlite3.Error) as exc:
        raise ReceiptError("legacy receipt sidecar cannot be read") from exc

    directory = _instance_dir(Path(vault_root), str(instance_id))
    records, issues = _chain_state(directory)
    if issues:
        raise ReceiptError("legacy receipt chain requires reconciliation")
    anchor_record = next(
        (
            record
            for record in records
            if record.get("seq") == sequence and record.get("hash") == digest
        ),
        None,
    )
    if anchor_record is None or not _scanned_locator_matches(
        Path(vault_root), str(instance_id), records, sequence, str(digest), locator, offset
    ):
        raise ReceiptError("legacy receipt chain is not anchored at rollback D1")
    tail_seq, tail_hash = _tail(records)
    if (
        (durable_seq, durable_hash) != (tail_seq, tail_hash)
        or (observed_seq, observed_hash) != (tail_seq, tail_hash)
        or not _scanned_locator_matches(
            Path(vault_root),
            str(instance_id),
            records,
            tail_seq,
            tail_hash,
            str(head_path),
            int(head_offset),
        )
    ):
        raise ReceiptError("legacy receipt head is not the verified durable tail")
    return {
        "instance_id": str(instance_id),
        "seq": tail_seq,
        "hash": tail_hash,
        "path": str(head_path),
        "byte_offset": int(head_offset),
    }


def _scanned_locator_matches(
    vault_root: Path,
    instance_id: str,
    records: list[dict[str, Any]],
    durable_seq: int,
    durable_hash: str,
    locator: str | None,
    byte_offset: int | None,
    *,
    checkpoint: request_budget.ReadCheckpoint | None = None,
) -> bool:
    if locator is None or byte_offset is None:
        return False
    if durable_seq == 0:
        return durable_hash == GENESIS_HASH and locator == "" and byte_offset == 0
    record = None
    for item in records:
        if checkpoint is not None:
            checkpoint()
        if item.get("seq") == durable_seq:
            record = item
            break
    if record is None or record.get("hash") != durable_hash:
        return False
    try:
        target = _resolve_locator(vault_root, instance_id, locator)
    except ReceiptError:
        return False
    return (
        Path(str(record.get("_path", ""))) == target
        and record.get("_offset") == byte_offset
        and _durable_locator_matches(
            vault_root,
            instance_id,
            durable_seq,
            durable_hash,
            locator,
            byte_offset,
        )
    )


def _active_sidecar_anchor(
    vault_root: Path,
    *,
    evidence_root: Path | None = None,
) -> tuple[str, Path, tuple[int, str, int, str, str | None, int | None]] | None:
    instance_id = _read_sidecar_instance_id(vault_root)
    if instance_id is None:
        return None
    instance_dir = _instance_dir(evidence_root if evidence_root is not None else vault_root, instance_id)
    anchor = _read_sidecar_head(vault_root, instance_id)
    if anchor is None:
        raise ReceiptError("receipt sidecar is missing its active anchor")
    return instance_id, instance_dir, anchor


def _anchor_issues(
    vault_root: Path,
    instance_dir: Path,
    records: list[dict[str, Any]],
    anchor: tuple[int, str, int, str, str | None, int | None],
    *,
    checkpoint: request_budget.ReadCheckpoint | None = None,
) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    actual_seq, actual_hash = _tail(records)
    durable_seq, durable_hash, observed_seq, observed_hash, locator, byte_offset = anchor
    hashes = {}
    for item in records:
        if checkpoint is not None:
            checkpoint()
        hashes[item["seq"]] = item["hash"]
    if durable_seq > actual_seq or hashes.get(durable_seq, GENESIS_HASH) != durable_hash:
        issues.append({"code": "durable_anchor_divergence", "path": str(instance_dir), "detail": "durable head is not in chain"})
    if locator is None or byte_offset is None or (durable_seq > 0 and not locator):
        issues.append({
            "code": "locator_absent",
            "path": str(instance_dir),
            "detail": "durable head has no usable JSONL locator",
        })
    elif not _scanned_locator_matches(
        vault_root,
        instance_dir.name,
        records,
        durable_seq,
        durable_hash,
        locator,
        byte_offset,
        checkpoint=checkpoint,
    ):
        issues.append({
            "code": "locator_divergence",
            "path": str(instance_dir),
            "detail": "durable locator differs from the verified JSONL record",
        })
    if (observed_seq, observed_hash) != (actual_seq, actual_hash):
        code = "anchor_lag" if observed_seq < actual_seq else "truncated_tail"
        issues.append({"code": code, "path": str(instance_dir), "detail": "observed head differs from actual tail"})
    return issues


def verify_chain(
    vault_root: Path, *, authority_root: Path | None = None,
    checkpoint: request_budget.ReadCheckpoint | None = None,
) -> dict[str, Any]:
    """Verify physical evidence against its authority without changing either.

    Restore staging may hold destination evidence after rollback. Its separate
    authority root requires anchored instances: an invented chain must not gain
    restore admission, at the cost of refusing an unprovable stopped retry.

    `valid` means internally consistent and agreeing with every anchor that
    exists. Each instance also says whether a local anchor covers it
    (`anchored`), and `unanchored_instances` counts those that none covers. A
    consistently rewritten copy of a vault passes `valid` and reads as
    unanchored. It is not an issue: each machine anchors only its own instance,
    so a synced vault always holds instances that this machine cannot anchor.
    """
    if checkpoint is not None:
        checkpoint()
    instances: dict[str, dict[str, Any]] = {}
    all_issues: list[dict[str, str]] = []
    root = _events_root(vault_root)
    try:
        _validated_events_root(vault_root)
    except ReceiptError as exc:
        return {
            "valid": False,
            "issues": [{"code": "events_root_escape", "path": str(root), "detail": str(exc)}],
            "instances": instances,
            "unanchored_instances": 0,
        }
    active_anchor: tuple[str, Path, tuple[int, str, int, str, str | None, int | None]] | None = None
    anchor_root = authority_root if authority_root is not None else vault_root
    try:
        active_anchor = _active_sidecar_anchor(anchor_root, evidence_root=vault_root)
        if authority_root is not None and active_anchor is None:
            raise ReceiptError("destination receipt authority is absent")
    except ReceiptError as exc:
        code = (
            "invalid_instance_id"
            if "id is invalid" in str(exc)
            else "instance_path_escape"
            if "instance path" in str(exc)
            else "sidecar_read_error"
        )
        all_issues.append({"code": code, "path": str(root), "detail": str(exc)})
    active_seen = False
    if root.exists():
        for path in root.rglob("*"):
            if checkpoint is not None:
                checkpoint()
            if is_conflict_copy(path.name):
                all_issues.append({"code": "evidence_conflict", "path": str(path), "detail": "conflicted receipt evidence"})
        candidates = []
        for path in root.iterdir():
            if checkpoint is not None:
                checkpoint()
            if path.is_dir():
                candidates.append(path)
        for candidate in sorted(candidates):
            if checkpoint is not None:
                checkpoint()
            if active_anchor is not None and candidate.name == active_anchor[0]:
                active_seen = True
            try:
                instance_dir = _instance_dir(vault_root, candidate.name)
            except ReceiptError as exc:
                code = "invalid_instance_id" if "id is invalid" in str(exc) else "instance_path_escape"
                all_issues.append({"code": code, "path": str(candidate), "detail": str(exc)})
                continue
            records, issues = _chain_state(instance_dir, checkpoint=checkpoint)
            actual_seq, actual_hash = _tail(records)
            anchor = active_anchor[2] if active_anchor is not None and instance_dir.name == active_anchor[0] else None
            if anchor is None:
                try:
                    anchor = _read_sidecar_head(anchor_root, instance_dir.name)
                except ReceiptError as exc:
                    issues.append({"code": "sidecar_read_error", "path": str(instance_dir), "detail": str(exc)})
            if authority_root is not None and anchor is None:
                issues.append({"code": "anchor_absent", "path": str(instance_dir), "detail": "destination has no durable head for this instance"})
            if anchor is not None:
                issues.extend(_anchor_issues(vault_root, instance_dir, records, anchor, checkpoint=checkpoint))
            terminals: set[str] = set()
            terminal_phases: dict[str, set[str]] = {}
            for item in records:
                if checkpoint is not None:
                    checkpoint()
                if item.get("phase") in {"committed", "aborted"}:
                    terminals.add(str(item.get("causation_id")))
                    terminal_phases.setdefault(str(item.get("causation_id")), set()).add(str(item["phase"]))
            for causation_id, phases in terminal_phases.items():
                if checkpoint is not None:
                    checkpoint()
                if len(phases) > 1:
                    issues.append({"code": "competing_terminals", "path": str(instance_dir), "detail": causation_id})
            for item in records:
                if checkpoint is not None:
                    checkpoint()
                if item.get("phase") == "intent" and str(item.get("event_id")) not in terminals:
                    issues.append({"code": "unresolved_intent", "path": str(instance_dir), "detail": str(item.get("event_id"))})
            instances[instance_dir.name] = {
                "tail_seq": actual_seq,
                "tail_hash": actual_hash,
                "issues": issues,
                "path": str(instance_dir),
                "anchored": anchor is not None,
            }
            all_issues.extend(issues)
    if active_anchor is not None and not active_seen:
        instance_id, instance_dir, anchor = active_anchor
        issues = _anchor_issues(vault_root, instance_dir, [], anchor, checkpoint=checkpoint)
        instances[instance_id] = {
            "tail_seq": 0,
            "tail_hash": GENESIS_HASH,
            "issues": issues,
            "path": str(instance_dir),
            "anchored": True,
        }
        all_issues.extend(issues)
    return {
        "valid": not all_issues,
        "issues": all_issues,
        "instances": instances,
        "unanchored_instances": sum(1 for item in instances.values() if not item["anchored"]),
    }


def restore_evidence_paths(evidence_root: Path, *, authority_root: Path,
                           event_ids: frozenset[str]) -> set[str]:
    """Admit only destination-anchored evidence from the linked restore proposal."""
    result = verify_chain(evidence_root, authority_root=authority_root)
    if any(issue["code"] != "unresolved_intent" or issue["detail"] not in event_ids
           for issue in result["issues"]):
        raise ReceiptError("restore evidence has no exact destination authority")
    records = event_records(evidence_root)
    if any((record.get("event_id") if record.get("phase") == "intent"
            else record.get("causation_id")) not in event_ids for record in records):
        raise ReceiptError("restore evidence belongs to another proposal")
    paths = set()
    for instance_id in result["instances"]:
        instance = _instance_dir(evidence_root, instance_id)
        for path in instance.glob("*.jsonl"):
            if path.stat().st_nlink != 1:
                raise ReceiptError("restore evidence has another filesystem owner")
            paths.add(path.relative_to(evidence_root).as_posix())
    return paths


def register_state_resolver(operation: str, resolver: Callable[[Mapping[str, Any]], Any]) -> None:
    """Register an exact-state classifier supplied by a lifecycle integration."""
    _STATE_RESOLVERS[operation] = resolver


def unregister_state_resolver(operation: str) -> None:
    _STATE_RESOLVERS.pop(operation, None)


def _instance_dirs(vault_root: Path, checkpoint: Callable[[], None] | None) -> Iterator[Path]:
    root = _events_root(Path(vault_root))
    if not root.exists():
        return
    candidates = []
    with os.scandir(root) as entries:
        for entry in entries:
            if checkpoint is not None:
                checkpoint()
            if entry.is_dir():
                candidates.append(Path(entry.path))
    for candidate in sorted(candidates):
        if checkpoint is not None:
            checkpoint()
        yield _instance_dir(vault_root, candidate.name)


def _by_instance(
    vault_root: Path, read: Callable[[Path], list[dict[str, Any]]],
    checkpoint: Callable[[], None] | None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for instance_dir in _instance_dirs(vault_root, checkpoint):
        for record in read(instance_dir):
            if checkpoint is not None:
                checkpoint()
            records.append({
                key: value
                for key, value in record.items()
                if key not in {"_path", "_offset"}
            })
    return sorted(records, key=lambda item: (str(item.get("instance_id")), int(item.get("seq", 0))))


def event_records(vault_root: Path, *, checkpoint: Callable[[], None] | None = None) -> list[dict[str, Any]]:
    """Return every verified record. This parses the whole history."""

    def read(instance_dir: Path) -> list[dict[str, Any]]:
        records, issues = _chain_state(instance_dir, checkpoint=checkpoint)
        if issues:
            raise ReceiptError("receipt chain requires reconciliation")
        return records

    return _by_instance(vault_root, read, checkpoint)


def records_naming(vault_root: Path, values: set[str]) -> list[dict[str, Any]]:
    """Every verified record whose event id, causation id or prepared digest is one of ``values``.

    These say what happened to an item. Unlike ``event_records`` this verifies no file again whose
    bytes this process already verified, and parses only the lines that may name a value.
    """
    return _by_instance(
        vault_root, lambda instance_dir: _walk_instance(vault_root, instance_dir, wanted=values).records,
        None,
    )


def intent_bindings(vault_root: Path, *, checkpoint: Callable[[], None] | None = None) -> set[bytes]:
    """The ``intent_binding`` of every verified critical intent, for the lifecycle markers.

    The marker reader runs on ordinary reads while a delete or recovery is pending, so it must not
    read every closed file each time.
    """
    bound: set[bytes] = set()
    for instance_dir in _instance_dirs(vault_root, checkpoint):
        packed = _walk_instance(
            vault_root, instance_dir, checkpoint=checkpoint, reuse_by_attributes=True,
        ).intents
        bound.update(packed[at:at + _BINDING_BYTES] for at in range(0, len(packed), _BINDING_BYTES))
    return bound


def warm_kept_files(vault_root: Path, stop: threading.Event) -> None:
    """Verify each history once, so that the first lookup that needs it does not have to.

    One background pass of a serving process, with the walker that the lookups use. It gives way to
    requests, except while it holds the writer lock for the last part, and it ends when ``stop`` is
    set. A failure is logged and changes nothing: a later lookup reads and refuses on its own.
    """
    budget = foreground_priority.PassBudget()

    def checkpoint() -> None:
        foreground_priority.check_cancelled()
        # A wait for a request under the writer lock would hold up that request's own append.
        if not getattr(_RECEIPT_LOCK_DEPTH, "depths", None):
            foreground_priority.give_way(budget)

    try:
        with foreground_priority.cancellable(stop):
            for instance_dir in _instance_dirs(vault_root, checkpoint):
                # A retry would parse under the writer lock. This pass leaves a busy history to its reader.
                _walk_instance(vault_root, instance_dir, checkpoint=checkpoint, retry_under_lock=False)
    except foreground_priority.BulkCancelled:
        pass
    except Exception:  # noqa: BLE001 - a background pass never takes the service down
        log.warning("receipt history warm-up stopped; a later lookup verifies it", exc_info=True)


def reconcile(
    vault_root: Path,
    *,
    dry_run: bool = False,
    state_resolver: Callable[[Mapping[str, Any]], Any] | None = None,
) -> dict[str, Any]:
    """Preview from a read-only snapshot or repair under the append lock."""
    if dry_run:
        report = _reconcile_locked(vault_root, dry_run=True, state_resolver=state_resolver)
    else:
        with _receipt_lock(vault_root):
            report = _reconcile_locked(vault_root, dry_run=False, state_resolver=state_resolver)
    # Lifecycle markers are durable transaction guards in their own right.
    # Scan them even when the critical intent already has a terminal (notably a
    # recovery crash after terminal fsync but before tombstone removal).
    from . import lifecycle

    lifecycle_report = lifecycle.reconcile(vault_root, dry_run=dry_run)
    report["lifecycle"] = lifecycle_report
    report["repairs"] = [*report["repairs"], *lifecycle_report["repairs"]]
    report["verification"] = verify_chain(vault_root)
    report["unresolved"] = [
        issue
        for issue in report["verification"]["issues"]
        if issue["code"] == "unresolved_intent"
    ]
    return report


def close_exit_gap(vault_root: Path) -> bool:
    """Count the one disclosure that a killed process wrote but did not count. True when there was one.

    An append writes its line and then the observed head. A process that is killed between the two leaves one line
    past the head, and every later receipt is refused as stale. That line is a true record, because its release was
    checked before it was written. Nothing else is repaired: a longer gap, another kind of event, a line that does not
    follow the head, or a durable head that does not match stays refused until an operator reconciles.
    """
    with _receipt_lock(vault_root):
        active = _active_sidecar_anchor(vault_root)
        if active is None:
            return False
        instance_id, instance_dir, (durable_seq, durable_hash, observed_seq, observed_hash, locator, offset) = active
        tail = _read_tail_record(instance_dir) if instance_dir.is_dir() else None
        if (
            tail is None
            or (tail["seq"], tail["prev"]) != (observed_seq + 1, observed_hash)
            or tail["durable"]
            or tail["event_type"] not in ("disclosure", "credential_block")
            or locator is None
            or offset is None
            or not _durable_locator_matches(vault_root, instance_id, durable_seq, durable_hash, locator, offset)
        ):
            return False
        # An intent without a terminal belongs to the write that is under way, so no state settles it here.
        def undecided(_intent: Mapping[str, Any]) -> object:
            return object()

        gap = {"kind": "anchor", "instance_id": instance_id, "durable_seq": durable_seq, "observed_seq": tail["seq"]}
        if _reconcile_locked(vault_root, dry_run=True, state_resolver=undecided)["repairs"] != [gap]:
            return False
        _reconcile_locked(vault_root, state_resolver=undecided)
    log.warning("event=receipt_exit_gap_closed seq=%d", observed_seq + 1)
    return True


def _reconcile_locked(
    vault_root: Path,
    *,
    dry_run: bool = False,
    state_resolver: Callable[[Mapping[str, Any]], Any] | None = None,
) -> dict[str, Any]:
    """Repair only verified anchor lag and exact critical-event classifications."""
    report = verify_chain(vault_root)
    repairs: list[dict[str, Any]] = []
    root = _events_root(vault_root)
    try:
        _validated_events_root(vault_root)
    except ReceiptError:
        return {"dry_run": dry_run, "repairs": repairs, "unresolved": [], "verification": report}
    if not root.exists():
        return {"dry_run": dry_run, "repairs": repairs, "unresolved": [], "verification": report}
    for candidate in sorted(path for path in root.iterdir() if path.is_dir()):
        try:
            instance_dir = _instance_dir(vault_root, candidate.name)
        except ReceiptError:
            continue
        records, issues = _chain_state(instance_dir)
        if issues:
            continue
        actual_seq, actual_hash = _tail(records)
        try:
            anchor = _read_sidecar_head(vault_root, instance_dir.name)
        except ReceiptError:
            continue
        if anchor is None:
            continue
        durable_seq, durable_hash, observed_seq, observed_hash, locator, byte_offset = anchor
        hashes = {int(item["seq"]): str(item["hash"]) for item in records}
        if durable_seq > actual_seq or hashes.get(durable_seq, GENESIS_HASH) != durable_hash:
            continue
        target_durable_seq = durable_seq
        target_durable_hash = durable_hash
        target_observed_seq = observed_seq
        target_observed_hash = observed_hash
        anchor_repair = False
        if (observed_seq, observed_hash) != (actual_seq, actual_hash):
            if actual_seq < durable_seq:
                continue
            suffix = [item for item in records if observed_seq < item["seq"] <= actual_seq]
            promote_durable = bool(suffix) and all(item["durable"] for item in suffix)
            if promote_durable:
                target_durable_seq = actual_seq
                target_durable_hash = actual_hash
            target_observed_seq = actual_seq
            target_observed_hash = actual_hash
            repairs.append({
                "kind": "anchor",
                "instance_id": instance_dir.name,
                "durable_seq": target_durable_seq,
                "observed_seq": actual_seq,
            })
            anchor_repair = True

        target_record = (
            None
            if target_durable_seq == 0
            else next(
                (item for item in records if item.get("seq") == target_durable_seq),
                None,
            )
        )
        if target_durable_seq == 0:
            target_locator = ""
            target_offset = 0
        elif target_record is not None:
            target_locator = _relative_locator(vault_root, Path(str(target_record["_path"])))
            target_offset = int(target_record["_offset"])
        else:
            continue
        locator_matches_target = _scanned_locator_matches(
            vault_root,
            instance_dir.name,
            records,
            target_durable_seq,
            target_durable_hash,
            locator,
            byte_offset,
        )
        if not locator_matches_target and not anchor_repair:
            repairs.append({
                "kind": "locator",
                "instance_id": instance_dir.name,
                "durable_seq": target_durable_seq,
            })

        if not dry_run and (anchor_repair or not locator_matches_target):
            if target_durable_seq > durable_seq and target_record is not None:
                _fsync_durable_prefix(instance_dir, Path(str(target_record["_path"])))
                _fsync_durable_directories(vault_root, instance_dir)
            conn = store.open_connection(Path(vault_root))
            try:
                conn.execute(
                    "UPDATE receipts_head SET durable_seq=?, durable_hash=?, observed_seq=?, "
                    "observed_hash=?, path=?, byte_offset=? WHERE instance_id=?",
                    (
                        target_durable_seq,
                        target_durable_hash,
                        target_observed_seq,
                        target_observed_hash,
                        target_locator,
                        target_offset,
                        instance_dir.name,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        terminals = {str(item.get("causation_id")) for item in records if item.get("phase") in {"committed", "aborted"}}
        for item in records:
            event_id = str(item.get("event_id"))
            if item.get("phase") != "intent" or event_id in terminals:
                continue
            resolver = state_resolver or _STATE_RESOLVERS.get(str(item.get("operation")))
            if resolver is not None:
                parameters = inspect.signature(resolver).parameters
                current = resolver(vault_root, item) if len(parameters) >= 2 else resolver(item)
                phase = "committed" if current == item.get("target") else "aborted" if current == item.get("prior") else None
                if phase is None:
                    continue
                repairs.append({"kind": "terminal", "event_id": event_id, "phase": phase})
                if not dry_run:
                    terminal_event(vault_root, event_id, phase=phase)
    unresolved = [issue for issue in verify_chain(vault_root)["issues"] if issue["code"] == "unresolved_intent"]
    return {"dry_run": dry_run, "repairs": repairs, "unresolved": unresolved, "verification": verify_chain(vault_root)}
