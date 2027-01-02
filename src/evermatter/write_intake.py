"""Durable intake for saves that a busy mutation boundary would refuse.

A save that meets a busy boundary used to return ``MUTATION_BUSY`` and write
nothing, so it survived only if the agent remembered to send it again. In the
serving HTTP process an eligible save is accepted instead: its arguments go to
``.write-intake.sqlite`` in the vault's state directory and the caller gets a
``queued`` receipt. One drainer thread applies the queued saves, through
``writer_lease.invoke_command``, as the principal that sent each one, so every
ordinary check still runs. A login's saves apply in acceptance order. With the
receipt-scope index ready, a login's oldest open save waits for at most one
claim per other login once it is due and unheld. An append or create can pass
earlier saves of other logins only while all those saves are appends. Until the
index is ready, the drainer uses acceptance order across all logins
(`_claim_head`, `_held_by_order`).

Exactly once: the drainer replays a save under its own explicit identity,
``intake:<id>``, which the idempotency store keeps for 24 hours. Before the
replay writes its first canonical byte, the commit gate
(``writer_lease.validate_active_write_fence`` and the collection store's
transaction) records durably that this identity reached its commit, or refuses
the attempt uncommitted. After a stop, a row whose identity reached its commit
replays under the same identity, so the idempotency store resumes it or answers
``MUTATION_OUTCOME_UNKNOWN``; a row whose identity never reached it replays
under a fresh one. While a save is open, a resend with the original identity
returns the same receipt and runs nothing.

A save that fails for any reason other than contention stays ``failed`` with
its refusal and its arguments until the owner dismisses it
(``evermatter intake dismiss``). An applied save keeps its compact outcome and
drops its arguments; applied rows are pruned after seven days.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import math
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, get_args

from pydantic_core import to_jsonable_python

from . import (
    auth_sessions,
    cloud_cell,
    context_refs,
    request_budget,
    reserved_paths,
    save_answer,
    serving_vault,
    state_paths,
    write_intake_access,
    write_intake_bound_target,
    writer_lease,
)
from .cli_ops import OpError
from .governance.principal import RequestPrincipal

if TYPE_CHECKING:
    from .governance.policy import Policy
    from .writer_lease import ClaimState, ReplayOrigin

log = logging.getLogger(__name__)

STORE_ID = "write-intake-store"
OWNER = "write_intake"
NAMESPACE = "queued-write/"
REF_PREFIX = f"{context_refs.SCHEME}://{NAMESPACE}"
MODE = "queued-write"

QUEUED = "queued"
APPLYING = "applying"
APPLIED = "applied"
FAILED = "failed"
_OPEN_STATES = (QUEUED, APPLYING)
ACCEPTED = "accepted"
COMMITTED = "committed"

#: Explicit lookup makes a stateless read independent of backlog and conversation labels.
_PENDING_REFS_CAP = 5
_PENDING_READ_SECONDS = 0.05

#: Refusals that prove nothing committed because the boundary or the store was
#: busy, or because another write moved what the call prepared. Closed protocol
#: codes: only these turn into a queued receipt.
ACCEPTED_REFUSALS = frozenset({  # nosemgrep: ep-word-set -- closed public error codes of the mutation protocol.
    "MUTATION_BUSY", "MUTATION_WARMING", "COLLECTION_STORE_BUSY", "COLLECTION_STORE_BASIS_MOVED",
})
#: Replay outcomes that are not final: the drainer tries the same identity again
#: later. An outcome-unknown or acknowledgement-pending replay resolves on a
#: same-identity retry, which the idempotency store answers.
#: `MUTATION_OUTCOME_UNKNOWN` is not here: the idempotency store keeps it for good, so it is final.
#: Retry outcomes whose work may still commit after the replay ends; their requeue marks the
#: identity as reaching its commit, so a reclaim reuses it instead of replaying under a fresh one.
UNCERTAIN_REFUSALS = frozenset({  # nosemgrep: ep-word-set -- closed public error codes of the mutation protocol.
    "MUTATION_ACKNOWLEDGEMENT_PENDING",
    # Committed, terminal not persisted: its own remediation is a same-identity retry.
    "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN",
})
#: A read-only refusal comes before any work, so it is certain and never fails a row: the row waits for a
#: process without the mode. The guard serves a replay, so this covers only a refusal from below the guard.
#: A lease that was lost or could not be confirmed clears without a change to the save, so the row waits for it too.
RETRY_REFUSALS = (
    ACCEPTED_REFUSALS | UNCERTAIN_REFUSALS | serving_vault.READ_ONLY_CODES | writer_lease.TRANSIENT_WRITER_CODES
)
#: An applied save whose reply names rows or files it did not apply: the save fails, with its arguments.
INCOMPLETE_SAVE = "SAVE_INCOMPLETE"
#: The login behind a save no longer vouches for it: the save fails, with its arguments.
LOGIN_REVOKED = "INTAKE_LOGIN_REVOKED"
#: The session store could not say whether the login still holds: the save waits and is retried.
LOGIN_UNREADABLE = "INTAKE_LOGIN_UNREADABLE"
_REQUEST_NAMESPACE = uuid.UUID("5d1f3c62-8a7e-4f0b-9c2d-6e4b1a7f3c90")

MAX_ARGUMENT_BYTES = 4 * 1024 * 1024
APPLIED_RETENTION_SECONDS = 7 * 24 * 60 * 60.0
_APPLIED_PRUNE_ROWS = 64
FIRST_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 30.0
#: Long enough for an ordinary boundary wait (99% of direct commits waited under 1.6 s on a busy
#: personal service), short enough that a busy caller gets its receipt at once.
_DEFAULT_INTAKE_WAIT_SECONDS = 2.0
#: How long retryable refusals may hold a save at the head of its login's queue, and every save that waits for it,
#: before it fails with its input kept (operator decision, 2026-11-30).
_DEFAULT_HEAD_WAIT_SECONDS = 30 * 60.0
#: What a receipt says of a file that the boundary refused in a partly stored batch: while the service retries it,
#: after the head wait ended its retries, after a later pass failed without writing, and after one that may have.
_RETRYING_FILE_REASON = "The boundary was busy; this file is not stored yet. The service retries it on this receipt."
_GAVE_UP_FILE_REASON = "The boundary stayed busy; this file was not stored. Send the same save again to retry it."
_UNSTORED_FILE_REASON = "This file was not stored; the failure above says why. Send it again in a new save."
_UNCONFIRMED_FILE_REASON = "The service could not confirm whether this file was stored. Check it before sending it again."
_DISMISS_RECLAIM_LOCK_SECONDS = 1.0
_MAX_INTAKE_WAIT_SECONDS = 600.0
#: A claim that one bounded read could not read in time is read again after this pause, until the intake wait ends.
_CLAIM_READ_PAUSE_SECONDS = 0.025
#: What a call spends on its claim once its intake wait is over: reading the claim again after a miss, or the wait of
#: its own route for an answer that the claim can also give.
_CLAIM_ANSWER_SECONDS = 0.25
_STORE_TIMEOUT_SECONDS = 5.0
#: One `unsettled_writes` read opens the store and runs a few bounded seeks; a miss shows unknown.
#: It leaves room for a loaded host to open the store. The look for saves that a call touched has the
#: same bound, and a recall reads twice, so it can wait for two of them.
_UNSETTLED_READ_SECONDS = 0.5
#: Reads that fail in a row log one warning per this many seconds, however many replies they reach.
_UNSETTLED_WARNING_SECONDS = 60.0
_unsettled_warning_lock = threading.Lock()
_unsettled_warned_at: float | None = None
# One receipt snapshot's allowance covers the store open and its reads. A miss refuses retryably,
# so it must leave room for a loaded host to open the store.
_RECEIPT_SNAPSHOT_SECONDS = 0.25
#: A release check that verifies a login clears its marks within this allowance and the request's budget. It leaves
#: room for a loaded host to open the store; a miss leaves the marks to the login's next verified save.
_FORGET_UNVERIFIED_SECONDS = 0.25
_UNRESOLVED_CACHE_LIMIT = 256
_RETRY_BINDING_COLUMNS = (
    "intake.id, intake.seq, intake.principal, intake.state, intake.accepted_at, intake.finished_at, "
    "intake.error_code, intake.commit_reached, intake.generation, "
    f"{write_intake_access.retry_deadline_sql()} AS retry_deadline, "
    f"{write_intake_access.unresolved_effect_sql()} AS unresolved_effect, "
    f"{write_intake_access.queues_again_sql()} AS queues_again"
)


def _retry_binding(conn: sqlite3.Connection) -> str:
    """The columns that answer a resend. Only a store that had a save with an earlier claim has the claim's key."""
    keyed = "replay_key" in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
    return f"{_RETRY_BINDING_COLUMNS}, {'intake.replay_key' if keyed else 'NULL AS replay_key'}"


# Cold attachment preparation can install the private store before the acceptance timer starts.
_ATTACHMENT_PREPARATION_SQL_SECONDS = 0.25
_ATTACHMENT_RECEIPT_SQL_SECONDS = 0.15
_ATTACHMENT_RELEASE_SQL_SECONDS = 0.05
_ATTACHMENT_RECLAIM_INTERVAL = 30.0
_ATTACHMENT_PREPARATION_GRACE = 60.0
_ATTACHMENT_RECLAIM_BATCH = 4
_SCOPE_BATCH_SECONDS = 0.1
_SCOPE_BATCH_INTERVAL = 0.02
_SCOPE_ALIAS_SECONDS = 0.25
_SCOPE_INDEX_LOCK_SECONDS = 0.05
_SCOPE_INDEX_RETRY_SECONDS = 30.0
#: How often a drainer looks again at a row that another live process is applying.
_OTHER_OWNER_POLL_SECONDS = 5.0
#: How long the drainer waits before it looks again at a head receipt whose store request still runs in this process.
_RUNNING_RECEIPT_POLL_SECONDS = 0.2
#: This many lookup errors before a definite answer ends the head save. A timeout neither counts
#: as an error nor clears the errors already seen for that save.
_REFUSAL_LOOKUP_ERROR_LIMIT = 3
#: Per vault and per save (id and replay generation): the run of failed lookups. Per save, because logins take
#: turns: a save of another login claimed between two lookups must not restart this save's count.
_REFUSAL_LOOKUP_ERRORS: dict[Path, dict[tuple[str, int], int]] = {}
#: An idle drainer waits for an acceptance; this read-only re-check only covers a missed one.
_IDLE_RECHECK_SECONDS = 300.0
_OUTCOME_LIMIT_BYTES = 16 * 1024
_LIST_LIMIT = 50
_STABLE_READ_ATTEMPTS = 3
#: How long a resend waits for an in-flight acceptance of its own origin; the acceptance itself is
#: bounded by the store retries, well inside this.
_ACCEPT_WAIT_SECONDS = 60.0

StoreMode = Literal["read", "write", "create"]
SourceIntakeMode = Literal["off", "recover", "accept"]


@dataclass(frozen=True, slots=True)
class _AdmissionLimits:
    max_open: int
    max_bytes: int

    @classmethod
    def configured(cls) -> _AdmissionLimits | None:
        if os.environ.get("EVERMATTER_EARLY_WRITE_RECEIPTS") != "1":
            return None

        def positive_limit(name: str, default: int) -> int:
            try:
                value = int(os.environ.get(name, str(default)))
            except ValueError:
                return default
            return value if 0 < value < 2**63 else default

        return cls(positive_limit("EVERMATTER_WRITE_INTAKE_MAX_OPEN", 256),
                   positive_limit("EVERMATTER_WRITE_INTAKE_MAX_BYTES", 256 * 1024 * 1024))


def enabled() -> bool:
    """Whether acceptance is on. Off still drains what is queued."""
    return os.environ.get("EVERMATTER_BUSY_INTAKE", "1").strip().lower() not in {"0", "false"}  # nosemgrep: ep-word-membership -- the env switch's closed off spellings.


def intake_wait_seconds() -> float:
    """How long an eligible save waits for the boundary before it is queued."""
    try:
        wait = float(os.environ.get("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", _DEFAULT_INTAKE_WAIT_SECONDS))
    except ValueError:
        return _DEFAULT_INTAKE_WAIT_SECONDS
    if not math.isfinite(wait):
        return _DEFAULT_INTAKE_WAIT_SECONDS
    return min(max(0.0, wait), _MAX_INTAKE_WAIT_SECONDS)


def head_wait_seconds() -> float:
    """How long retryable refusals may hold the save at the head of the queue before it fails."""
    try:
        wait = float(os.environ.get("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", _DEFAULT_HEAD_WAIT_SECONDS))
    except ValueError:
        return _DEFAULT_HEAD_WAIT_SECONDS
    return wait if math.isfinite(wait) and wait > 0 else _DEFAULT_HEAD_WAIT_SECONDS


def store_path(vault_root: Path) -> Path:
    return state_paths.vault_state_dir(vault_root) / ".write-intake.sqlite"


def ref_for(intake_id: str) -> str:
    return f"{REF_PREFIX}{intake_id}"


def _iso(epoch: float | None) -> str | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds")


def _json(value: Any) -> str:
    """Canonical JSON of a JSON-mode value; raises on anything JSON cannot hold."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _report_json(value: Any) -> str:
    """JSON of a reply or refusal kept for the owner to read; a value JSON cannot hold reads as text."""
    return _json(to_jsonable_python(value, fallback=str))


# --------------------------------------------------------------------------- store


@contextmanager
def _store(
    vault_root: Path, *, mode: StoreMode, deadline: float | None = None
) -> Iterator[sqlite3.Connection]:
    """Open the intake store under the private-state ceremony.

    ``create`` can make the external store. ``write`` opens the existing store read-write
    and ``read`` opens it read-only. Both raise ``FileNotFoundError`` when no store exists.
    All modes keep custody in the external state directory. A ``deadline`` (a
    ``time.monotonic()`` value) bounds the waits for the identity coordination and for SQLite's
    locks: a wait that would pass it raises instead.
    """
    conn = connect(vault_root, mode=mode, deadline=deadline)
    try:
        yield conn
    finally:
        conn.close()


def connect(
    vault_root: Path, *, mode: StoreMode, deadline: float | None = None
) -> sqlite3.Connection:
    """A connection to the intake store, opened under the private-state ceremony.

    The caller closes it.
    """
    root = Path(vault_root).resolve()
    path = store_path(root)
    create = mode == "create"
    with reserved_paths._subsystem_authority_scope(OWNER):  # noqa: SLF001
        with reserved_paths._identity_coordination_scope(  # noqa: SLF001
            root, descriptor_ids=(STORE_ID,), identity_may_change=create, deadline=deadline
        ):
            with reserved_paths._sqlite_owner_target_scope(  # noqa: SLF001
                root, path, STORE_ID, create=create
            ) as retained:
                return _open(root, path, retained, mode, deadline=deadline)


def _limit_sqlite_work(conn: sqlite3.Connection, deadline: float | None) -> None:
    if deadline is not None:
        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 100)


def _store_contention(error: BaseException) -> bool:
    """Whether `error` is a time bound, a busy vault or a held store lock, which passes without a change to the store."""
    if isinstance(error, TimeoutError):
        return True
    if isinstance(error, OpError):
        return error.code == "MUTATION_BUSY"
    if isinstance(error, sqlite3.OperationalError):
        primary = getattr(error, "sqlite_errorcode", 0) & 0xFF
        return primary in (sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return False


@contextmanager
def _receipt_store_contention() -> Iterator[None]:
    try:
        yield
    except (TimeoutError, OpError, sqlite3.OperationalError) as error:
        if not _store_contention(error):
            raise
        raise _scoped_retry_unavailable() from None


@contextmanager
def _bounded_receipt_snapshot(
    vault_root: Path, *, seconds: float | None = None,
) -> Iterator[sqlite3.Connection]:
    """Keep the retained claim and caller-scope reads within one snapshot and allowance."""
    deadline = time.monotonic() + (_RECEIPT_SNAPSHOT_SECONDS if seconds is None else seconds)
    with _receipt_store_contention(), _store(vault_root, mode="read", deadline=deadline) as conn:
        remaining_ms = math.floor((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            raise _scoped_retry_unavailable()
        conn.execute(f"PRAGMA busy_timeout={remaining_ms}")
        _limit_sqlite_work(conn, deadline)
        conn.execute("BEGIN")
        yield conn
        if time.monotonic() >= deadline:
            raise _scoped_retry_unavailable()


@contextmanager
def _bounded_attachment_receipt_write(vault_root: Path) -> Iterator[sqlite3.Connection]:
    deadline = time.monotonic() + _ATTACHMENT_RECEIPT_SQL_SECONDS
    with _receipt_store_contention(), _write(vault_root, deadline=deadline, work_deadline=deadline) as conn:
        yield conn


@contextmanager
def _write(
    vault_root: Path, *, create: bool = False, deadline: float | None = None, work_deadline: float | None = None,
    wait_for_lock: bool = True,
) -> Iterator[sqlite3.Connection]:
    with _store(vault_root, mode="create" if create else "write", deadline=deadline) as conn:
        if not wait_for_lock:
            conn.execute("PRAGMA busy_timeout=0")
        elif deadline is not None:
            # Opening the store used part of the time, so the wait for the write lock gets only what is left.
            left = min(_STORE_TIMEOUT_SECONDS, max(0.0, deadline - time.monotonic()))
            conn.execute(f"PRAGMA busy_timeout={int(left * 1000)}")
        _limit_sqlite_work(conn, deadline)
        conn.execute("BEGIN IMMEDIATE")
        _limit_sqlite_work(conn, work_deadline)
        try:
            yield conn
            conn.commit()
        except BaseException:
            if deadline is not None or work_deadline is not None:
                conn.set_progress_handler(None, 0)
            conn.rollback()
            raise


def _open(
    root: Path, path: Path, retained: Path, mode: StoreMode, *, deadline: float | None = None
) -> sqlite3.Connection:
    wait = _STORE_TIMEOUT_SECONDS if deadline is None else min(_STORE_TIMEOUT_SECONDS, max(0.0, deadline - time.monotonic()))
    if mode == "create":
        retained.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(retained, timeout=wait, check_same_thread=False)
    else:
        if not retained.exists():
            raise FileNotFoundError(retained)
        # `mode=rw` opens the existing file and never creates one.
        # A replay's connection is used by the commit gate on the store thread, under the replay's lock.
        conn = sqlite3.connect(
            f"{retained.as_uri()}?mode={'rw' if mode == 'write' else 'ro'}", uri=True, timeout=wait,
            check_same_thread=False,
        )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={int(wait * 1000)}")
        if mode != "read":
            # A queued receipt promises custody: it must survive a power loss, not only a kill.
            conn.execute("PRAGMA synchronous=FULL")
        if mode == "create":
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS intake ("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, origin TEXT, origin_ttl REAL, "
                "command TEXT NOT NULL, arguments TEXT, principal TEXT NOT NULL, surface TEXT, "
                "state TEXT NOT NULL, owner TEXT, attempts INTEGER NOT NULL DEFAULT 0, "
                "accepted_at REAL NOT NULL, updated_at REAL NOT NULL, next_attempt_at REAL NOT NULL, "
                "error_code TEXT, error TEXT, outcome TEXT, finished_at REAL, "
                "generation INTEGER NOT NULL DEFAULT 0, commit_reached INTEGER NOT NULL DEFAULT 0, named_at REAL, "
                "input_manifest TEXT, "
                f"{_DECLARATION_COLUMN})"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS intake_state ON intake(state, seq)")
            # One open save per original identity: a resend while it is open gets its receipt.
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS intake_open_origin ON intake(origin) "
                "WHERE origin IS NOT NULL AND state IN ('queued', 'applying')"
            )
            _add_declaration_marker(conn)
            from . import write_intake_kept

            write_intake_kept.ensure_schema(conn)
            conn.commit()
        reserved_paths._publish_sqlite_owner_family(root, path, STORE_ID, conn)  # noqa: SLF001
    except BaseException:
        conn.close()
        raise
    return conn


def may_change_declaration(command: Any, arguments: Any) -> bool:
    """Whether a queued save of `command` with these JSON `arguments` may change a declaration before a later save
    replays. It is decided once, when the save is accepted, and kept in `declaration_change`, because a replay
    drops the arguments.

    A command that declares `sets_any_frontmatter_field` may, whichever page it names: only its own
    resolution, when it applies, decides which page that is. A command of
    `operation_entries.declaring_commands` may when it carries a `DECLARATION_FIELDS` field other
    than null, such as a manifest's text or a Records save's `new_fields`; MCP stores a field the
    caller left unset as null. Arguments that are not an object may too.
    """
    from . import operation_entries

    if command.sets_any_frontmatter_field:
        return True
    if command.name not in operation_entries.declaring_commands():
        return False
    return not isinstance(arguments, Mapping) or any(
        arguments.get(name) is not None for name in operation_entries.DECLARATION_FIELDS)


def collection_titles_given(command: Any, arguments: Any) -> frozenset[str] | None:
    """The keys (`vault.title_key`) of the collection titles that a save of `command` with these JSON `arguments` may
    bring into being, or None where it may give any title. It is decided from the arguments, which a replay drops, so
    a caller that holds a save that has ended has no answer and takes it as None.

    A save gives the title of the manifest it carries (`manifest_text`: a creation, or a revision that may retitle)
    and, where it starts a collection from a row (`new_collection`), the title it names its collection by. Fields
    that a row save adds (`new_fields`) give no title. A command that sets a frontmatter field may retitle a
    manifest it names, so it may give any. A text whose title cannot be read may give any too.
    """
    from . import operation_entries, vault

    if command.sets_any_frontmatter_field or not isinstance(arguments, Mapping):
        return None
    if command.name not in operation_entries.declaring_commands():
        return frozenset()
    keys: set[str] = set()
    text = arguments.get(operation_entries.MANIFEST_TEXT_FIELD)
    if text is not None:
        try:
            title = vault.parse_frontmatter(text)[0].get("title")
        except Exception:  # noqa: BLE001 - a manifest that cannot be read has no title that this can name
            return None
        if not isinstance(title, str) or not title.strip():
            return None
        keys.add(vault.title_key(title))
    if arguments.get("new_collection") is not None:
        named = arguments.get("collection")
        if not isinstance(named, str) or not named.strip():
            return None
        keys.add(vault.title_key(named))
    return frozenset(keys)


def _may_give_title(command: Any, stored: Any, title_key: str) -> bool:
    """Whether a save of `command`, whose stored JSON arguments are `stored`, may bring a collection titled `title_key`
    into being. A save that has ended keeps no arguments, so it may."""
    try:
        arguments = json.loads(stored) if isinstance(stored, str) else None
    except ValueError:
        return True
    titles = collection_titles_given(command, arguments) if arguments is not None else None
    return titles is None or title_key in titles


def _names_an_ordinary_page(vault_root: Path, target: Any) -> bool:
    """Whether `target` names, as a path, only existing pages that hold no declaration.

    A declaration lives in a collection's manifest (`structured_collections.MANIFEST_FILENAME`, the one name a
    manifest has) or in a vocabulary registry's overlay, under a schema folder or wherever an instance binding
    puts it with its spec's suffix. A path that names an existing file is never resolved as a title
    (`page_names.resolve_page`), so each file it can spell is the page the save edits. Any other value, a title,
    an id, a ref or a path to no file, may name a declaration.
    """
    from . import layout, memory_refs, page_names, structured_collections, vocabulary
    from .governance import egress
    from .vault_store import read

    if not isinstance(target, str) or not target.strip() or memory_refs.names_reference(target):
        return False
    overlay_suffixes = {spec.overlay(Path()).suffix.casefold() for spec in vocabulary.registry_specs().values()}
    schema_folders = tuple(f"{layout.schema_folder(kind).casefold()}/" for kind in layout.Layout)
    found = False
    with egress.decide_without_receipt(vault_root):
        for spelling in page_names.path_spellings(target.strip()):
            try:
                if not read.holds_file(vault_root, spelling):
                    continue
            except (OSError, ValueError):
                return False
            path = PurePosixPath(spelling)
            # Case folds because a case-insensitive vault serves each of these under any case.
            if (path.name.casefold() == structured_collections.MANIFEST_FILENAME.casefold()
                    or path.suffix.casefold() in overlay_suffixes
                    or path.as_posix().casefold().startswith(schema_folders)):
                return False
            found = True
    return found


#: The most saves after a mark that `declaration_pages_changed_since` reads; a longer run leaves the check to replay.
_DECLARATION_SCAN_ROWS = 64


def declaration_pages_changed_since(
    vault_root: Path, marker: int, *, seconds: float, title_key: str | None = None,
) -> bool | None:
    """Whether a save at or after `marker` may have changed a page that holds a declaration; None where unknown.

    `declaration_changed_since` counts every save that may change a declaration, including an edit of any page,
    because the relation barrier reads that answer too: an edit can change any page's status. A declared value
    reads only manifests and registry overlays, so this reads the saves from the mark to the last one that may
    change a declaration, at most `_DECLARATION_SCAN_ROWS`, and counts an edit only where it can reach one of
    those pages (`_names_an_ordinary_page`). A missing `seq` in that run is a save that was withdrawn, pruned
    or moved, which may have changed a declaration, so the answer is unknown. `seconds` bounds the query and the
    page checks together.

    A caller that reads only what one collection title names passes that title's key. A save that carries a
    manifest or starts a collection then counts only where it may give that title (`collection_titles_given`); a save
    that has ended keeps no arguments, so it counts. An edit counts as before.
    """
    from .commands import PRODUCT_COMMANDS

    # The page arguments of the commands that set a frontmatter field, as the command registry declares them.
    page_arguments = sorted({
        role.argument for command in PRODUCT_COMMANDS if command.sets_any_frontmatter_field
        for role in command.path_roles if role.value_kind == "path"
    })
    extracts = "".join(
        ", CASE WHEN i.declaration_change IS NOT 0 THEN json_extract(i.arguments, ?) END" for _ in page_arguments)
    # Only a caller that narrows by title reads the stored arguments, which carry a manifest's whole text.
    saved = "CASE WHEN i.declaration_change IS NOT 0 THEN i.arguments END" if title_key is not None else "NULL"
    deadline = time.monotonic() + seconds
    rows = _declaration_query(
        vault_root, seconds,
        f"SELECT s.last_seq, i.seq, i.command, i.declaration_change, {saved}{extracts} "
        "FROM intake_declaration_state s JOIN intake i ON i.seq BETWEEN ? AND s.last_seq "
        "WHERE s.id = 1 ORDER BY i.seq LIMIT ?",
        (*(f'$."{name}"' for name in page_arguments), marker, _DECLARATION_SCAN_ROWS + 1),
        empty=(), all_rows=True,
    )
    if not rows or len(rows) > _DECLARATION_SCAN_ROWS or rows[-1][0] != rows[-1][1]:
        return None
    if [row[1] for row in rows] != list(range(marker, rows[-1][1] + 1)):
        return None
    for _last, _seq, name, declares, stored, *targets in rows:
        if declares == 0:
            continue
        # The page checks read files, so `seconds` bounds them too; a check cut short answers unknown.
        if time.monotonic() >= deadline:
            return None
        command = command_named(name)
        if command is None or not command.sets_any_frontmatter_field:
            if title_key is not None and command is not None and not _may_give_title(command, stored, title_key):
                continue
            return True
        named = {role.argument for role in command.path_roles if role.value_kind == "path"}
        if not named or not all(
            _names_an_ordinary_page(vault_root, target)
            for argument, target in zip(page_arguments, targets, strict=True) if argument in named
        ):
            return True
    return False


#: The column that keeps `may_change_declaration` for each save, one definition for a new store and an upgraded
#: one. A writer that does not know the column, such as an earlier release after a rollback, leaves it NULL, and
#: NULL counts as may change: only a 0 that an acceptance wrote says that a save cannot.
_DECLARATION_COLUMN = "declaration_change INTEGER"
def _add_replay_key(conn: sqlite3.Connection) -> None:
    """Add the columns only a save with an earlier claim writes; other stores never gain them."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
    if "replay_key" not in columns:
        conn.execute("ALTER TABLE intake ADD COLUMN replay_key TEXT")
    if "replay_digest" not in columns:
        conn.execute("ALTER TABLE intake ADD COLUMN replay_digest TEXT")
    if "replay_runs" not in columns:
        # An earlier release that ignores it only settles the save through its claim, and never runs it twice.
        conn.execute("ALTER TABLE intake ADD COLUMN replay_runs INTEGER")
    from . import write_intake_kept

    conn.execute(write_intake_kept.REPLAY_KEY_INDEX)


#: A save's stored title is display text for the `unsettled_writes` block; it never needs more.
_TITLE_CHARS = 200


#: At most this much of a collection's name stands beside an item's title, so a long one never pushes the title out.
_BESIDE_CHARS = 60


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _stored_title(arguments: Mapping[str, Any], command: Any) -> str | None:
    """The save's title, else the file name of the first place its custody declares as its target.

    A new row or plan item carries its title in the item it adds: the custody declares the collection profile and the
    argument that holds the item. Its collection stands beside it, so a reader knows where to look. An edit keeps the
    collection alone, because its values hold the new title, which the store may not have yet. A collection's manifest
    file name says nothing, so its folder stands for it.
    """
    title = arguments.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()[:_TITLE_CHARS]
    from . import commands

    try:
        custody = commands.save_custody(command, arguments)
        target = custody.target_values(arguments)[0] if custody is not None else None
    except Exception:  # noqa: BLE001 - a save that names no target stays untitled and still queues
        log.debug("write intake could not read the target of a %s save", command.name, exc_info=True)
        return None
    named = arguments.get(custody.names_itself) if custody is not None and custody.names_itself is not None else None
    if isinstance(named, str) and named.strip():
        return named.strip()[:_TITLE_CHARS]
    # The target is a vault path; the person knows the note by its file name, not by the folders above it.
    path = PurePosixPath(target.strip() if isinstance(target, str) else "")
    name = path.parent.name if path.name == "_collection.md" else path.name
    if custody is not None and custody.effect == "append" and custody.profile is not None and custody.values is not None:
        item = arguments.get(custody.values)
        for value in (item.get("title"), item.get("name")) if isinstance(item, Mapping) else ():
            if isinstance(value, str) and value.strip():
                # A collection named by its id has no name to show.
                beside = f" ({name[:_BESIDE_CHARS]})" if name and not _is_uuid(name) else ""
                return f"{value.strip()[:_TITLE_CHARS - len(beside)]}{beside}"[:_TITLE_CHARS]
    return name[:_TITLE_CHARS] or None


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _add_titles(conn: sqlite3.Connection) -> None:
    """Keep each save's bounded title beside it, so a reply names a save without reading its arguments."""
    if _has_table(conn, "intake_titles"):
        return
    conn.execute("CREATE TABLE intake_titles (seq INTEGER PRIMARY KEY, title TEXT NOT NULL)")
    # Older writers delete rows too; the trigger keeps the titles in step with them.
    conn.execute("CREATE TRIGGER intake_titles_drop AFTER DELETE ON intake "
                 "BEGIN DELETE FROM intake_titles WHERE seq = OLD.seq; END")
    conn.execute(_TITLES_FOLLOW_SEQUENCE)


_TITLES_FOLLOW_SEQUENCE = ("CREATE TRIGGER IF NOT EXISTS intake_titles_sequence AFTER UPDATE OF seq ON intake "
                           "BEGIN UPDATE intake_titles SET seq = NEW.seq WHERE seq = OLD.seq; END")


def _add_declaration_marker(conn: sqlite3.Connection) -> None:
    """Start the declaration marker with a single seek, in the caller's write transaction."""
    present = conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='intake_declaration_state'"
    ).fetchone()
    if present is not None:
        return
    if "declaration_change" not in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}:
        conn.execute(f"ALTER TABLE intake ADD COLUMN {_DECLARATION_COLUMN}")
    conn.execute("CREATE TABLE intake_declaration_state ("
                 "id INTEGER PRIMARY KEY CHECK(id=1), last_seq INTEGER NOT NULL)")
    # A legacy save may change a declaration. The primary-key seek covers all legacy saves at once.
    conn.execute("INSERT INTO intake_declaration_state VALUES (1, COALESCE((SELECT MAX(seq) FROM intake), 0))")
    # Older writers run this trigger too. Their omitted column is NULL and must count as a possible change.
    conn.execute(_declaration_marker_trigger("intake_declaration_on_insert", "INSERT"))
    conn.execute(_declaration_marker_trigger("intake_declaration_on_move", "UPDATE OF seq"))


def _declaration_marker_trigger(name: str, event: str) -> str:
    """A save that may change a declaration moves the marker to its seq, when it is added or moves to the tail."""
    return (f"CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON intake WHEN NEW.declaration_change IS NOT 0 "
            "BEGIN UPDATE intake_declaration_state SET last_seq = MAX(last_seq, NEW.seq) WHERE id = 1; END")


def _follow_sequence_moves(conn: sqlite3.Connection) -> None:
    """Keep each seq-keyed side table in step when a save's seq moves; a store from before these triggers gains them."""
    write_intake_access.follow_sequence_moves(conn)
    if _has_table(conn, "intake_titles"):
        conn.execute(_TITLES_FOLLOW_SEQUENCE)
    if _has_table(conn, "intake_declaration_state"):
        conn.execute(_declaration_marker_trigger("intake_declaration_on_move", "UPDATE OF seq"))


# --------------------------------------------------------------------------- identity and eligibility


def receipt_eligible(principal: RequestPrincipal | None) -> bool:
    """Receipt access and replay require a direct owner request."""
    from .governance.raw_protection import is_owner

    return (principal is not None and is_owner(principal)
            and principal.verified_authorization_session is None and principal.authorization_session_id is None)


def principal_record(principal: RequestPrincipal | None) -> dict[str, Any] | None:
    """The stored form of an owner principal, or ``None`` for a caller whose authority may not be replayed.

    Only the owner (`raw_protection.is_owner`) is stored. A delegated authorization session can
    be narrowed or revoked after the save is accepted, so replaying it later could exceed what
    the owner still grants; such a caller keeps the busy refusal. The origin-session binding
    of a local or remote client is kept, so the replay rechecks the login that sent the save.
    The same test gates who reads queued saves: they hold exactly these callers' arguments.
    """
    from . import auth_sessions
    if principal is None or not receipt_eligible(principal):
        return None
    binding = principal.client_binding
    origin = principal.origin_session
    family = auth_sessions.current_receipt_family(principal)
    return {
        "audience_id": principal.audience_id,
        "surface": principal.surface,
        "session_id": principal.session_id,
        "purpose": principal.purpose,
        "issuer_family": principal.issuer_family,
        "remote_owner": bool(principal.remote_owner),
        "local_owner": bool(principal.local_owner),
        "administrative_ingress": bool(principal.administrative_ingress),
        **({"receipt_family": family} if family is not None else {}),
        "client_binding": (
            {"issuer": binding.issuer, "client_id": binding.client_id} if binding is not None else None
        ),
        "origin_session": (
            {"session_id": origin.session_id, "generation": origin.generation, "audience": origin.audience}
            if origin is not None
            else None
        ),
    }


def restore_principal(record: Mapping[str, Any]) -> Any:
    """The principal of a stored record. A replay restores it through `replay_scope` instead."""
    from .governance import principal as principal_module

    binding = record.get("client_binding")
    origin = record.get("origin_session")
    return principal_module.RequestPrincipal(
        audience_id=record["audience_id"],
        surface=record.get("surface") or "library",
        session_id=record.get("session_id"),
        purpose=record.get("purpose"),
        issuer_family=record.get("issuer_family"),
        remote_owner=bool(record.get("remote_owner")),
        local_owner=bool(record.get("local_owner")),
        administrative_ingress=bool(record.get("administrative_ingress")),
        client_binding=(
            principal_module.ClientBinding(issuer=binding["issuer"], client_id=binding["client_id"])
            if isinstance(binding, Mapping)
            else None
        ),
        origin_session=(
            principal_module.OriginSessionBinding(
                session_id=origin["session_id"], generation=origin["generation"], audience=origin["audience"]
            )
            if isinstance(origin, Mapping)
            else None
        ),
    )


def surface_record() -> dict[str, Any] | None:
    from . import capabilities

    descriptor = capabilities.current_active_surface()
    if descriptor is None:
        return None
    return {
        "surface": descriptor.surface,
        "profile": descriptor.profile,
        "tier2_enabled": descriptor.tier2_enabled,
        "tool_shape": descriptor.tool_shape,
        # Stated only where it is not the list that every client gets, so every other record reads as before.
        **({} if descriptor.tool_list == capabilities.FULL_LIST else {"tool_list": descriptor.tool_list}),
    }


def restore_surface(record: Mapping[str, Any] | None, command_name: str) -> Any:
    from . import capabilities

    if record is None:
        return None
    return capabilities.ActiveSurfaceDescriptor(
        surface=record["surface"],
        profile=record["profile"],
        tier2_enabled=bool(record["tier2_enabled"]),
        product_commands=(command_name,),
        tool_shape=record.get("tool_shape") or "grouped",
        tool_list=record.get("tool_list") or capabilities.FULL_LIST,
    )


@dataclass(frozen=True)
class _Claim:
    id: str
    command: str
    arguments: dict[str, Any]
    principal: dict[str, Any]
    surface: dict[str, Any] | None
    attempts: int
    generation: int
    origin: str | None
    origin_ttl: float | None
    commit_reached: bool = False
    inputs: dict[str, Any] | None = None
    #: The dispatcher identity of an identical claim that was still executing when this save was accepted.
    #: The replay settles through it, so it returns that claim's terminal and never writes a second time.
    replay_key: str | None = None
    #: That claim's argument digest. The receipt keeps a fetched Source without its signed links, so the replay
    #: names the claim by this digest instead of one computed from the arguments it kept.
    replay_digest: str | None = None
    #: That claim was unread, or its outcome unknown, when the save was accepted, so the save may still have to run:
    #: the replay runs it through that claim, unless the claim proves by then that it landed.
    runs_through_claim: bool = False
    accepted_at: float = 0.0
    #: The reply of an earlier replay of this attached Source batch that stored some files while the boundary
    #: refused others. The next replay commits only the refused files and carries the stored outcomes.
    progress: dict[str, Any] | None = None
    requeued_refusal: str | None = None
    #: The save was stored before the issuer could verify its login (`write_intake_capacity.hold_unverified`).
    unverified: bool = False
    page_keys: dict[str, str | None] = field(default_factory=dict)

    def claim_window(self) -> float | None:
        """How old the claim that this save runs through may be and still answer it.

        The sender's retry window ends at the acceptance: a wait in the queue makes no claim older.
        """
        if self.origin_ttl is None:
            return None
        return self.origin_ttl + max(0.0, time.time() - self.accepted_at)


@dataclass
class _Replay:
    """One replay attempt of a claimed save, visible to the commit gate through `_REPLAY`."""

    vault_root: Path
    claim: _Claim
    commit_reached: bool = False
    rolled_back_error: Exception | None = None
    proved_retry_refusal: Exception | None = None
    handed_off_refusal: str | None = None
    reclaimed_refusal: bool = False
    requested_commit_confirmed: bool = False
    closed: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    #: Opened before the dispatcher runs, so the commit gate's marker is one commit on an open
    #: connection, not an open, a coordination and a close under the vault boundary.
    conn: sqlite3.Connection | None = None
    #: The drainer's stop. Once set, the dispatcher's waits end, so a stop never waits out a busy
    #: boundary or a warm-up, and a refusal that proves nothing committed requeues the save.
    stop: threading.Event | None = None


_REPLAY: contextvars.ContextVar[_Replay | None] = contextvars.ContextVar("exomem_intake_replay", default=None)
#: The redeem whose merged call runs (`write_intake_redeem.Running`). The kept row is its entry, so
#: the call queues nothing and keeps no row of its own.
_REDEEM: contextvars.ContextVar[Any] = contextvars.ContextVar("exomem_intake_redeem", default=None)
_WAIT_CAP: contextvars.ContextVar[tuple[float, float] | None] = contextvars.ContextVar(
    "exomem_intake_wait_cap", default=None
)


_QUEUEABLE: contextvars.ContextVar[bool] = contextvars.ContextVar("exomem_intake_queueable", default=False)
#: Set around a save that a waiting sender runs on arrival: its answer is the send's exit, so the save
#: never queues to land later, and its own idempotency key settles a withheld reply instead.
_UNQUEUED: contextvars.ContextVar[bool] = contextvars.ContextVar("exomem_intake_unqueued", default=False)


@contextmanager
def never_queued() -> Iterator[None]:
    """Run the calls inside without the intake: a busy refusal answers at once, nothing lands later."""
    token = _UNQUEUED.set(True)
    try:
        yield
    finally:
        _UNQUEUED.reset(token)


def queues_busy_refusal() -> bool:
    """Whether a busy refusal of this call's write, with nothing committed, is queued and lands later."""
    return _QUEUEABLE.get()


def busy_wait_cap(*, initial_attempt: bool = False) -> float | None:
    """The deadline (monotonic) by which an eligible save stops waiting and is queued, if any.

    An interactive covered save under the answer budget stops waiting at W and answers busy, so W is its deadline.
    """
    answer = save_answer.wait_deadline()
    if answer is not None:
        return answer
    budget = _WAIT_CAP.get()
    if budget is None:
        return None
    started, deadline = budget
    # Zero skips the contention retries but still allows one ordinary store acquire.
    if initial_attempt and deadline == started:
        return None
    return deadline


@contextmanager
def uncapped() -> Iterator[None]:
    """Let the calls inside wait past the cap of `busy_wait_cap`.

    For the step that says how the caller's save ended. The save spent the cap before it, and a refusal here would
    read as a save that never began.
    """
    cap = _WAIT_CAP.set(None)
    try:
        with save_answer.unbounded():
            yield
    finally:
        _WAIT_CAP.reset(cap)


def intake_replay_running() -> bool:
    """Whether this call is the intake's own replay of a queued save, whose caller was answered at queueing."""
    return _REPLAY.get() is not None


#: Set while `background_call` runs a command, whose outcome its own handle names (a queued receipt, an import id or an acquisition ref).
_BACKGROUND: contextvars.ContextVar[bool] = contextvars.ContextVar("exomem_background_call", default=False)


@dataclass(slots=True)
class Resend:
    """Whether the admission found an earlier send of the save that is being served."""

    found: bool = False


_RESEND: contextvars.ContextVar[Resend | None] = contextvars.ContextVar("exomem_intake_resend", default=None)


@contextmanager
def noticing_resend() -> Iterator[Resend]:
    """Tell the caller whether the save served inside is a resend.

    The admission says so. The reply cannot: an unsettled receipt says `committed: false` after its save landed, and
    the first reply of a slow save has the same shape as a resend's.
    """
    resend = Resend()
    token = _RESEND.set(resend)
    try:
        yield resend
    finally:
        _RESEND.reset(token)


def note_resend() -> None:
    """An earlier send of this save exists, so the reading before it may hold the save's own rules."""
    if (resend := _RESEND.get()) is not None:
        resend.found = True


def background_call_running() -> bool:
    """Whether this call runs under `background_call`: a drainer replay or a filer's save, which a handle of its own names.

    A link acquisition's client waits its own bounded wait for its filing and then holds the acquisition ref."""
    return _BACKGROUND.get()


def replay_stop_event() -> threading.Event | None:
    """The drainer's stop when this thread replays a queued save, else ``None``.

    The dispatcher's waits end once it is set, so stopping the drainer never waits for them.
    """
    replay = _REPLAY.get()
    return None if replay is None else replay.stop


def replay_stopping() -> bool:
    """Whether this thread replays a queued save whose drainer is stopping.

    The warm-up wait, the turn wait and the store queue wait end then. A guard wait inside one
    attempt still runs to its own short bound.
    """
    stop = replay_stop_event()
    return stop is not None and stop.is_set()


def note_proved_retry_refusal(error: Exception) -> None:
    """Link an exact idempotency refusal to this replay, never to a later error."""
    replay = _REPLAY.get()
    if replay is not None:
        replay.proved_retry_refusal = error


def _refusal_scope(vault_root: Path) -> str:
    return hashlib.sha256(os.fsencode(store_path(vault_root))).hexdigest()


def refusal_receipt_binding() -> tuple[Path, str, str, int] | None:
    """The receiving intake store, exact receipt and replay generation for a replay's no-effect proof."""
    replay = _REPLAY.get()
    if replay is None:
        return None
    return replay.vault_root, _refusal_scope(replay.vault_root), replay.claim.id, replay.claim.generation


def _retained_refusal(vault_root: Path, intake_id: str, generation: int) -> bool | None:
    """Whether this replay identity's attempt left a retained refusal.

    None means the store cannot say in time. Any other failure of the lookup raises.
    """
    from . import writer_lease

    store = writer_lease.get_manager().idempotency
    try:
        return store.holds_refusal(_refusal_scope(vault_root), intake_id, generation)
    except TimeoutError:
        log.info("write intake could not check save %s for a retained refusal in time", intake_id)
        return None


def _retained_refusal_payload(vault_root: Path, intake_id: str, generation: int) -> dict[str, Any] | None:
    """The public refusal that this replay identity's attempt left, or None when none is proved.

    A lookup that cannot say, or fails, proves nothing, so the caller keeps its own outcome.
    """
    from . import writer_lease

    store = writer_lease.get_manager().idempotency
    try:
        return store.retained_refusal(_refusal_scope(vault_root), intake_id, generation)
    except TimeoutError:
        log.info("write intake could not read the retained refusal of save %s in time", intake_id)
    except Exception:  # noqa: BLE001 - an unreadable refusal leaves the outcome as the replay found it
        log.warning("write intake could not read the retained refusal of save %s", intake_id, exc_info=True)
    return None


def _refusal_lookup_keeps_failing(vault_root: Path, intake_id: str, generation: int) -> bool:
    """Count one more failed lookup for this save and replay identity.

    True once the run of failures reaches its limit, which also clears the count.
    """
    runs = _REFUSAL_LOOKUP_ERRORS.setdefault(vault_root, {})
    save = (intake_id, generation)
    count = runs.pop(save, 0) + 1
    if count < _REFUSAL_LOOKUP_ERROR_LIMIT:
        runs[save] = count
        return False
    return True


def _refusal_lookup_answered(vault_root: Path, intake_id: str, generation: int) -> None:
    """A definite lookup answer ends this save's run of failures."""
    runs = _REFUSAL_LOOKUP_ERRORS.get(vault_root)
    if runs is not None:
        runs.pop((intake_id, generation), None)


def _end_unchecked_save(
    conn: sqlite3.Connection, row: sqlite3.Row, now: float,
) -> tuple[str | None, str, float | None]:
    """End a save whose retained-refusal lookup keeps failing; it keeps arguments and identity."""
    failure = OpError(
        "RETAINED_REFUSAL_LOOKUP_FAILED",
        "the service could not check whether an earlier attempt of this queued save was refused",
        "Check the failed save in review using its receipt before trying again.",
        details={"status": "failed", "committed": False},
    ).as_public_dict()
    expiry = conn.execute(
        "UPDATE intake SET state = ?, owner = NULL, error_code = ?, error = ?, updated_at = ?, "
        "finished_at = ? WHERE id = ? "
        f"RETURNING {write_intake_access.retry_deadline_sql()}",
        (FAILED, failure["code"], _json(failure), now, now, row["id"]),
    ).fetchone()[0]
    return row["origin"], row["id"], expiry


def unsettled_refusal_receipts(vault_root: Path, receipt_ids: Sequence[str]) -> frozenset[str] | None:
    """An unproved intake snapshot can never expire a refusal witness."""
    try:
        with _bounded_receipt_snapshot(vault_root) as conn:
            return frozenset(receipt_id for receipt_id, in conn.execute(
                "SELECT id FROM intake WHERE id IN (SELECT value FROM json_each(?)) AND state IN (?, ?)",
                (_json(receipt_ids), QUEUED, APPLYING),
            ))
    except (OSError, sqlite3.Error, OpError, RuntimeError, ValueError):
        return None


def authorize_handed_off_refusal(error: OpError) -> None:
    """The contention dispatcher has admitted a further attempt after this refusal."""
    from . import mutation_journal

    replay = _REPLAY.get()
    if replay is not None and replay.proved_retry_refusal is not None and any(
        cause is replay.proved_retry_refusal for cause in mutation_journal._causes(error)
    ):
        replay.handed_off_refusal = error.code


def replay_can_reclaim(code: str, *, protocol_retry: bool) -> bool:
    """Require an active replay and a retry grant for this exact stored refusal."""
    replay = _REPLAY.get()
    if replay is None:
        return protocol_retry
    return not replay.closed and (protocol_retry or code == replay.claim.requeued_refusal
                                  or code == replay.handed_off_refusal)


def prepare_refusal_retry() -> None:
    """Clear the superseded commit marker before replacing an exact no-effect proof."""
    replay = _REPLAY.get()
    if replay is None:
        return
    try:
        with replay.lock:
            if replay.closed:
                raise RuntimeError("the replay closed before the retry was admitted")
            if replay.commit_reached:
                conn = replay.conn
                if conn is None:
                    raise RuntimeError("the replay has no open intake connection")
                (timeout_ms,) = conn.execute("PRAGMA busy_timeout").fetchone()
                try:
                    # The exact refusal is still held by the idempotency writer. Never make it wait on intake.
                    conn.execute("PRAGMA busy_timeout=0")
                    _write_replay_commit_marker(replay, reached=False)
                finally:
                    conn.execute(f"PRAGMA busy_timeout={int(timeout_ms)}")
                replay.commit_reached = False
            replay.reclaimed_refusal = True
    except (OSError, sqlite3.Error, RuntimeError) as error:
        raise OpError(
            "MUTATION_BUSY", "the service could not open a new attempt for the queued save",
            "Nothing to do: the service tries the queued save again.",
            details={"status": "retryable", "committed": False},
        ) from error


def mark_replay_reached_commit() -> None:
    """Record, before a queued save's replay writes its first canonical byte, that it reached its commit.

    The commit gates call this; a redeem only notes it, and outside both it does nothing. The first call of an attempt
    writes `commit_reached` for the row's current replay identity. A marker that cannot be
    written refuses the attempt as `MUTATION_BUSY` with `committed: false`, so nothing commits
    and the drainer tries again: an unmarked commit could be replayed under a fresh identity
    after a stop, and so land twice.
    """
    replay = _REPLAY.get()
    if replay is None:
        if (redeem := _REDEEM.get()) is not None:
            redeem.commit_reached = True
        return
    with replay.lock:
        # A late worker can commit only if its replay recorded the marker before closing.
        if replay.commit_reached:
            return
        try:
            _mark_commit_reached(replay)
        except Exception as error:
            log.warning("write intake could not mark %s as reaching its commit", replay.claim.id, exc_info=True)
            raise OpError(
                "MUTATION_BUSY",
                "the queued save could not record that it reached its commit, so nothing was written",
                "Nothing to do: the service applies the queued save again.",
                details={"status": "retryable", "committed": False},
            ) from error
        replay.commit_reached = True


def _mark_uncertain(replay: _Replay) -> None:
    """Mark an identity whose work may still commit; the requeue marks it again if this fails."""
    with replay.lock:
        if replay.commit_reached:
            return
        try:
            _mark_commit_reached(replay)
        except Exception:  # noqa: BLE001 - the requeue's own mark is the fallback
            log.warning("write intake could not mark %s before its requeue", replay.claim.id, exc_info=True)
            return
        replay.commit_reached = True


def _mark_commit_reached(replay: _Replay) -> None:
    _write_replay_commit_marker(replay, reached=True)


def _write_replay_commit_marker(replay: _Replay, *, reached: bool) -> None:
    conn, claim = replay.conn, replay.claim
    if replay.closed or conn is None:
        raise RuntimeError("the replay has no open intake connection")
    conn.execute("BEGIN IMMEDIATE")
    try:
        cursor = conn.execute(
            "UPDATE intake SET commit_reached = ? WHERE id = ? AND generation = ? AND state = ?",
            (int(reached), claim.id, claim.generation, APPLYING),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("the queued save is no longer claimed by this replay")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


# --------------------------------------------------------------------------- drainers


_DRAINERS: dict[Path, Drainer] = {}
_DRAINERS_LOCK = threading.Lock()


def drainer_for(vault_root: Any) -> Drainer | None:
    try:
        key = Path(vault_root).resolve()
    except (TypeError, OSError):
        return None
    with _DRAINERS_LOCK:
        return _DRAINERS.get(key)


def prepare(vault_root: Path) -> Drainer:
    """Keep durable retry checking available before an HTTP worker starts draining."""
    key = Path(vault_root).resolve()
    with _DRAINERS_LOCK:
        drainer = _DRAINERS.get(key)
        if drainer is None:
            drainer = _DRAINERS[key] = Drainer(key)
        return drainer


def start(vault_root: Path) -> Drainer:
    """Start this process's drainer for one vault."""
    drainer = prepare(vault_root)
    drainer.start()
    return drainer


def stop(vault_root: Path, *, worker: Drainer | None = None, timeout: float = 10.0) -> None:
    """Stop the current drainer, or only the named worker when its owner asks."""
    key = Path(vault_root).resolve()
    with _DRAINERS_LOCK:
        drainer = _DRAINERS.get(key)
        if drainer is None or (worker is not None and drainer is not worker):
            return
        del _DRAINERS[key]
    drainer.stop(timeout=timeout)


def _note_finished(
    vault_root: Path, origin: str | None, intake_id: str, expires_at: float | None, *, state: str,
) -> None:
    with _DRAINERS_LOCK:
        drainer = _DRAINERS.get(Path(vault_root).resolve())
    if drainer is not None:
        drainer.note_finished(origin, intake_id, expires_at, state=state)


def _note_failed(vault_root: Path) -> None:
    with _DRAINERS_LOCK:
        drainer = _DRAINERS.get(Path(vault_root).resolve())
    if drainer is not None:
        drainer.note_failed()


def _owner_identity() -> tuple[str | None, Path]:
    from . import writer_lease

    store = writer_lease.get_manager().idempotency
    return store.owner_id, store.state_dir


def _owner_alive(owner: str | None, mine: str | None, state_dir: Path) -> bool:
    from . import writer_lease

    if owner is None:
        return False
    if owner == mine:
        return True
    return writer_lease._probe_owner_liveness(state_dir, owner)  # noqa: SLF001


@dataclass(frozen=True)
class _FinishedOrigin:
    intake_id: str
    state: str
    retained_until: float


@dataclass
class _OriginFlight:
    accepted: str | None = None
    settled: set[str] = field(default_factory=set)


class Drainer:
    """The one thread that applies one vault's queued saves, taking turns between logins (`_claim_head`).

    It also keeps the in-memory index that lets a save that never met contention skip the
    store: the origins of open saves, and of finished saves while their original identity's
    retry window lasts. The index is loaded once at start and kept current on acceptance
    and finish.
    """

    def __init__(self, vault_root: Path) -> None:
        self.vault_root = vault_root
        self.capacity_limits = _AdmissionLimits.configured()
        self._capacity_ready = False
        self._capacity_retry_at = 0.0
        self._kept_schema_ready = False
        self._condition = threading.Condition()
        self._stop = threading.Event()
        #: The head wait lives in this drainer only: `stop` discards it, so a restart counts the wait again.
        self._head_wait = _HeadWait()
        self._thread: threading.Thread | None = None
        self._starting = False
        #: Open saves, or None while unknown: a store that could not be read counts as non-empty.
        self._open: int | None = None
        self._indexed = False
        self._retry_indexes_needed = False
        self._scope_index_needed = False
        self._scope_retry_at = 0.0
        self._scope_alias_check_at = 0.0
        self._input_reclaim_at = 0.0
        self._scope_alias_worker = threading.BoundedSemaphore(1)
        self._retry_index_upgrade = threading.Lock()
        self._open_origins: dict[str, str] = {}
        self._finished_origins: dict[str, _FinishedOrigin] = {}
        self._unresolved_origins: dict[str, str] = {}
        self._unresolved_missing = False
        self._terminal_coverage_from: float | None = None
        #: Whether the intake may hold attachment receipts for `recover` mode to settle; None until a load reads it.
        #: Only `accept` mode adds one, so a process in `recover` mode only ever learns that none are left.
        self._source_receipts: bool | None = None
        #: A resend waits for the previous send and can observe its acceptance across settlement.
        self._accepting: dict[str, _OriginFlight] = {}
        #: Acceptances between their durable insert and `note_accepted`.
        self._inserting = 0
        #: A store read repeats if a local origin changed while the read was in progress.
        self._origin_revision = 0
        #: A reply skips the store read for `unsettled_writes` only while a read under the current
        #: failure revision found nothing unsettled and nothing is open. None at start, so the first
        #: reply after a restart reads.
        self._failure_revision = 0
        self._settled_revision: int | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    @property
    def alive(self) -> bool:
        """Whether the drainer thread still runs, a stopped drainer's replay in flight included."""
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        with self._condition:
            if self._starting or self.running or self._stop.is_set():
                return
            self._starting = True
        try:
            try:
                self._load()
            except Exception:  # noqa: BLE001 - draining can recover when the store becomes readable
                log.warning("write intake could not read its store at start; the backlog is unknown", exc_info=True)
            with self._condition:
                if not self._stop.is_set():
                    thread = threading.Thread(
                        target=contextvars.Context().run, args=(self._loop,), name="exomem-write-intake", daemon=True,
                    )
                    thread.start()
                    self._thread = thread
        finally:
            with self._condition:
                self._starting = False

    def stop(self, *, timeout: float) -> None:
        self._stop.set()
        self.notify()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def notify(self) -> None:
        with self._condition:
            self._condition.notify_all()

    def note_failed(self) -> None:
        with self._condition:
            self._failure_revision += 1
            self._settled_revision = None

    def unsettled_revision(self) -> int | None:
        """The failure revision a reply reads under, or None while nothing can be unsettled."""
        with self._condition:
            if self._settled_revision == self._failure_revision and self._open == 0:
                return None
            return self._failure_revision

    def note_settled(self, revision: int) -> None:
        with self._condition:
            if self._failure_revision == revision:
                self._settled_revision = revision

    def backlog(self) -> int | None:
        """Open saves, or None while the store has not been read."""
        with self._condition:
            return self._open

    def _backlog_unsettled(self) -> bool:
        # A save between its durable insert and its count is already queued: a later save waits behind it.
        return self._open is None or self._open > 0 or self._inserting > 0

    def has_backlog(self) -> bool:
        with self._condition:
            return self._backlog_unsettled()

    def mark_scope_index_needed(self) -> None:
        with self._condition:
            self._scope_index_needed = True
            self._condition.notify_all()

    def prepare_retained_origins(self, deadline: float, *, work_deadline: float) -> None:
        """Qualify a legacy store on its first save, before choosing a new execution."""
        if not self._retry_indexes_needed:
            return
        from . import request_budget

        budget = request_budget.current()
        if budget is not None:
            work_deadline = min(work_deadline, budget.deadline - request_budget.DELIVERY_RESERVE_SECONDS)
        deadline = min(deadline, work_deadline)
        try:
            if not self._retry_index_upgrade.acquire(timeout=max(0.0, deadline - time.monotonic())):
                raise TimeoutError("another save is preparing legacy receipts")
            try:
                if not self._retry_indexes_needed:
                    return
                # The intake wait bounds lock contention. A short wait must still allow the
                # one-time build to finish after SQLite grants the transaction.
                with _write(self.vault_root, deadline=deadline, work_deadline=work_deadline) as conn:
                    _add_retry_indexes(conn)
                self._load(expect_store=True, deadline=work_deadline)
            finally:
                self._retry_index_upgrade.release()
        except Exception as error:  # noqa: BLE001 - an unreadable legacy receipt may already own this save
            raise OpError("MUTATION_BUSY", "the earlier save receipts could not be checked",
                          "Retry with the same idempotency key once the intake is available.",
                          details={"status": "retryable", "committed": None}) from error

    def enter(
        self, origin: str, *, hold_known: bool = False, require_running: bool = False,
    ) -> tuple[str, str] | None:
        """Admit one send of the save with this origin, atomically.

        While another send of the same save is in flight (waiting for the boundary or being
        queued), wait for it. Then return the intake id and state when the save
        is known, or mark this send in flight and return None; the caller ends that mark with
        `end_accept`. A retry that found no receipt can take the mark even if the cache still names one.
        """
        from . import writer_lease

        deadline = time.monotonic() + _ACCEPT_WAIT_SECONDS
        budget = request_budget.current()
        if budget is not None:
            # Never wait past the time the caller can still receive a reply.
            deadline = min(deadline, budget.deadline - request_budget.DELIVERY_RESERVE_SECONDS)
        ceiling = save_answer.ceiling_deadline()
        if ceiling is not None:
            deadline = min(deadline, ceiling)
        needs_slot = ceiling is not None and not save_answer.holds_entry_slot()
        with ExitStack() as waiting, self._condition:
            observed = None
            while (flight := self._accepting.get(origin)) is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._stop.is_set():
                    raise TimeoutError(f"a send of origin {origin[:12]} did not finish")
                if needs_slot:
                    login = save_answer.current_login()
                    if not writer_lease._take_capture_waiter_slot(login):  # noqa: SLF001 - share the boundary wait cap
                        raise TimeoutError("no slot to wait for the same save")
                    waiting.callback(writer_lease._release_capture_waiter_slot, login)  # noqa: SLF001
                    needs_slot = False
                self._condition.wait(min(remaining, 1.0))
                if flight.accepted is not None:
                    observed = (flight.accepted, QUEUED)
            if require_running and self._stop.is_set():
                raise TimeoutError("the intake stopped before admitting the save")
            known = observed or self._known(origin)
            if known is None or hold_known:
                self._accepting[origin] = _OriginFlight()
            return known

    def _known(self, origin: str) -> tuple[str, str] | None:
        """The intake id and state of an open save or a finished save still in its retry window."""
        intake_id = self._open_origins.get(origin)
        if intake_id is not None:
            return intake_id, QUEUED
        unresolved = self._unresolved_origins.get(origin)
        if unresolved is not None:
            return unresolved, FAILED
        finished = self._finished_origins.get(origin)
        if finished is None:
            return None
        now = time.time()
        if finished.retained_until <= now:
            self._terminal_coverage_from = max(self._terminal_coverage_from or now, now)
            del self._finished_origins[origin]
            return None
        return finished.intake_id, finished.state

    def retained_origin(self, origin: str) -> tuple[str, str] | None:
        with self._condition:
            return self._known(origin)

    def retry_index_may_miss(self, checked_at: float) -> bool:
        """Durable unresolved effects and backward clock steps require an indexed lookup."""
        with self._condition:
            cutoff = self._terminal_coverage_from
            return (not self._indexed or self._retry_indexes_needed or self._unresolved_missing
                    or (cutoff is not None and checked_at < cutoff))

    def begin_insert(self) -> None:
        with self._condition:
            self._inserting += 1

    def end_insert(self) -> None:
        with self._condition:
            self._inserting -= 1
            self._condition.notify_all()

    def end_accept(self, origin: str) -> None:
        with self._condition:
            self._accepting.pop(origin, None)
            self._condition.notify_all()

    def note_accepted(self, origin: str | None, intake_id: str, *, legacy_alias: bool = False) -> None:
        with self._condition:
            self._origin_revision += 1
            flight = self._accepting.get(origin) if origin is not None else None
            if flight is not None:
                flight.accepted = intake_id
            if flight is None or intake_id not in flight.settled:
                if self._open is not None:
                    self._open += 1
                if origin is not None:
                    self._open_origins[origin] = intake_id
            if legacy_alias:
                self._scope_alias_check_at = 0.0
            self._condition.notify_all()

    def note_finished(self, origin: str | None, intake_id: str, expires_at: float | None, *, state: str) -> None:
        now = time.time()
        with self._condition:
            self._origin_revision += 1
            flight = self._accepting.get(origin) if origin is not None else None
            if flight is not None:
                flight.settled.add(intake_id)
            if origin is not None and self._open_origins.get(origin) == intake_id:
                del self._open_origins[origin]
            if origin is not None and expires_at != float("inf") and self._unresolved_origins.get(origin) == intake_id:
                # A give-up that queued again and then settled follows the retry window from now on.
                del self._unresolved_origins[origin]
            if origin is not None and expires_at == float("inf"):
                if origin in self._unresolved_origins:
                    self._unresolved_origins.pop(origin)
                elif len(self._unresolved_origins) == _UNRESOLVED_CACHE_LIMIT:
                    self._unresolved_origins.pop(next(iter(self._unresolved_origins)))
                    self._unresolved_missing = True
                self._unresolved_origins[origin] = intake_id
                self._finished_origins.pop(origin, None)
                return
            previous_count = len(self._finished_origins)
            self._finished_origins = {
                key: value for key, value in self._finished_origins.items() if value.retained_until > now
            }
            if len(self._finished_origins) < previous_count or expires_at is not None and expires_at <= now:
                self._terminal_coverage_from = max(self._terminal_coverage_from or now, now)
            if origin is not None and expires_at is not None and expires_at > now:
                previous = self._finished_origins.get(origin)
                retained_until = expires_at if previous is None else max(expires_at, previous.retained_until)
                self._finished_origins[origin] = _FinishedOrigin(intake_id, state, retained_until)

    def _load(self, *, expect_store: bool = False, deadline: float | None = None) -> None:
        """Read the open count and the origin index in one query."""
        from . import write_intake_inputs as inputs

        for _attempt in range(_STABLE_READ_ATTEMPTS):
            with self._condition:
                seen = self._origin_revision
            now = time.time()
            retry_indexes_needed = False
            scope_index_needed = False
            terminal_coverage_from = None
            unresolved_origins: list[sqlite3.Row] = []
            source_receipts = False
            try:
                with _store(self.vault_root, mode="read", deadline=deadline) as conn:
                    _limit_sqlite_work(conn, deadline)
                    source_receipts = inputs.has_source_receipts(conn)
                    retry_indexes_needed = not _has_retry_index(conn)
                    scope_index_needed = not write_intake_access.indexed(conn)
                    rows = _load_origins(conn, now, include_failures=not retry_indexes_needed)
                    unresolved_origins = _load_recent_unresolved(conn) if scope_index_needed else (
                        write_intake_access.recent_unresolved(conn, _UNRESOLVED_CACHE_LIMIT + 1)
                    )
                    terminal_coverage_from = now
            except FileNotFoundError:
                if expect_store:
                    raise
                rows = []
            open_count = 0
            open_origins: dict[str, str] = {}
            finished_origins: dict[str, _FinishedOrigin] = {}
            # Sorting the selected rows preserves the expiry index scan and resolves legacy duplicates.
            for row in sorted(rows, key=lambda receipt: receipt["seq"]):
                if row["state"] not in _OPEN_STATES:
                    expiry = row["retry_deadline"]
                    previous = finished_origins.get(row["origin"])
                    finished_origins[row["origin"]] = _FinishedOrigin(
                        row["id"], row["state"], expiry if previous is None else max(expiry, previous.retained_until),
                    )
                    continue
                open_count += 1
                if row["origin"] is not None:
                    open_origins[row["origin"]] = row["id"]
            with self._condition:
                if self._origin_revision != seen:
                    continue
                self._open, self._indexed = open_count, True
                self._open_origins, self._finished_origins = open_origins, finished_origins
                self._terminal_coverage_from = terminal_coverage_from
                self._replace_unresolved_origins(unresolved_origins)
                self._retry_indexes_needed = retry_indexes_needed
                self._scope_index_needed = scope_index_needed
                self._source_receipts = source_receipts
                self._condition.notify_all()
                return
        raise RuntimeError("acceptances kept overlapping the intake index read")

    def may_hold_source_receipts(self) -> bool:
        """Whether `recover` mode has attachment receipts to settle; True while unknown, so none is skipped."""
        with self._condition:
            return self._source_receipts is not False

    def note_no_source_receipts(self) -> None:
        with self._condition:
            self._source_receipts = False

    def _replace_unresolved_origins(self, rows: list[sqlite3.Row]) -> None:
        self._unresolved_origins = {
            entry["origin"]: entry["id"] for entry in reversed(rows[:_UNRESOLVED_CACHE_LIMIT])
            if entry["unresolved"] and entry["origin"] is not None
        }
        self._unresolved_missing = len(rows) > _UNRESOLVED_CACHE_LIMIT

    def _refresh_open(self) -> None:
        """Recount open saves read-only; a failed read keeps the last known count."""
        if not self._indexed:
            self._load()
            return
        for attempt in range(_STABLE_READ_ATTEMPTS):
            with self._condition:
                seen = self._origin_revision
            try:
                with _store(self.vault_root, mode="read") as conn:
                    count = conn.execute(
                        "SELECT COUNT(*) FROM intake WHERE state IN (?, ?)", _OPEN_STATES
                    ).fetchone()[0]
            except FileNotFoundError:
                count = 0
            with self._condition:
                # An acceptance during the read may be missing from it; its own count stands.
                if self._origin_revision == seen or attempt == _STABLE_READ_ATTEMPTS - 1:
                    self._open = int(count) if self._origin_revision == seen else max(int(count), self._open or 0)
                    self._condition.notify_all()
                    return

    def _loop(self) -> None:
        backoff_failures = 0
        while not self._stop.is_set():
            capacity_retry = self._prepare_capacity()
            scope_retry = self._prepare_scope_index()
            alias_retry = self._prepare_scope_alias()
            try:
                due_in = self._drain_one()
                backoff_failures = 0
            except Exception:  # noqa: BLE001 - the drainer must outlive a store fault
                log.warning("write intake drain pass failed", exc_info=True)
                backoff_failures += 1
                due_in = min(MAX_BACKOFF_SECONDS, FIRST_BACKOFF_SECONDS * 2**backoff_failures)
            now = time.monotonic()
            if now >= self._input_reclaim_at:
                self._input_reclaim_at = now + _ATTACHMENT_RECLAIM_INTERVAL
                _reclaim_source_inputs(self.vault_root)
            if due_in is None:
                continue
            with self._condition:
                if self._stop.is_set():
                    return
                if self._scope_index_needed and scope_retry == math.inf:
                    # A reply asked for the index after this pass looked; its notify found nobody waiting.
                    continue
                if due_in != math.inf:
                    self._condition.wait(min(due_in, capacity_retry, scope_retry, alias_retry))
                elif self._open == 0:
                    # Nothing open: an acceptance notifies this wait. Checked under the condition,
                    # so an acceptance that came first is not missed.
                    self._condition.wait(min(capacity_retry, scope_retry, alias_retry, _IDLE_RECHECK_SECONDS))

    def _prepare_capacity(self) -> float:
        """Enroll old retained inputs a short transaction at a time while they can still settle."""
        from . import write_intake_capacity

        now = time.monotonic()
        if self._capacity_retry_at > now:
            return self._capacity_retry_at - now
        if not self._kept_schema_ready:
            # The kept caps hold in every mode, so their totals are installed whether or not admission is capped.
            try:
                self._kept_schema_ready = _install_kept_schema(self.vault_root)
            except (OSError, sqlite3.Error, OpError):
                log.debug("write intake could not install the kept totals", exc_info=True)
                self._capacity_retry_at = time.monotonic() + _SCOPE_INDEX_RETRY_SECONDS
                return _SCOPE_INDEX_RETRY_SECONDS
        if self.capacity_limits is None or self._capacity_ready:
            return math.inf
        try:
            with _attachment_intake_schema(self.vault_root) as conn:
                ready = write_intake_capacity.advance(conn, _OPEN_STATES)
        except (OSError, sqlite3.Error, OpError, write_intake_capacity.CapacityNotReady):
            log.debug("write intake could not enroll retained capacity", exc_info=True)
            delay = _SCOPE_INDEX_RETRY_SECONDS
        else:
            if ready:
                self._capacity_ready = True
                return math.inf
            delay = _SCOPE_BATCH_INTERVAL
        self._capacity_retry_at = time.monotonic() + delay
        return delay

    def _prepare_scope_index(self) -> float:
        """Give the scope projection a bounded turn, including while a save waits."""
        with self._condition:
            if not self._scope_index_needed or self._stop.is_set():
                return math.inf
            now = time.monotonic()
            remaining = self._scope_retry_at - now
            if remaining > 0:
                return remaining
        try:
            work_deadline = now + _SCOPE_INDEX_LOCK_SECONDS + _SCOPE_BATCH_SECONDS
            with _write(
                self.vault_root, deadline=now + _SCOPE_INDEX_LOCK_SECONDS, work_deadline=work_deadline,
            ) as conn:
                ready = write_intake_access.ensure_index(conn)
                if time.monotonic() >= work_deadline:
                    raise TimeoutError("receipt scope batch deadline ended")
        except Exception:  # noqa: BLE001 - derived index maintenance must not stop the only drainer
            log.debug("receipt scope is not indexed yet", exc_info=True)
            self._scope_retry_at = time.monotonic() + _SCOPE_INDEX_RETRY_SECONDS
            return _SCOPE_INDEX_RETRY_SECONDS
        self._scope_alias_check_at = 0.0
        if not ready:
            self._scope_retry_at = time.monotonic() + _SCOPE_BATCH_INTERVAL
            return _SCOPE_BATCH_INTERVAL
        try:
            with self._condition:
                seen = self._origin_revision
            with _bounded_receipt_snapshot(self.vault_root) as conn:
                unresolved_origins = write_intake_access.recent_unresolved(conn, _UNRESOLVED_CACHE_LIMIT + 1)
        except (OSError, sqlite3.Error, RuntimeError, OpError):
            # Keep the conservative overflow answer until the indexed lookup can replace it.
            self._scope_retry_at = time.monotonic() + _SCOPE_INDEX_RETRY_SECONDS
            return _SCOPE_INDEX_RETRY_SECONDS
        with self._condition:
            if self._origin_revision != seen:
                self._scope_retry_at = time.monotonic() + _SCOPE_BATCH_INTERVAL
                return _SCOPE_BATCH_INTERVAL
            self._replace_unresolved_origins(unresolved_origins)
            self._scope_index_needed = False
            self._condition.notify_all()
        return math.inf

    def _prepare_scope_alias(self) -> float:
        """Verify an alias without a write lock, or publish a bounded batch of its retry index."""
        with self._condition:
            remaining = self._scope_alias_check_at - time.monotonic()
            if remaining > 0:
                return remaining
            if self._stop.is_set():
                return math.inf
            seen = self._origin_revision
        pause = _SCOPE_BATCH_INTERVAL
        try:
            with _store(self.vault_root, mode="read", deadline=time.monotonic() + _SCOPE_INDEX_LOCK_SECONDS) as conn:
                pending = write_intake_access.next_legacy_alias(conn)
            if pending is None:
                pause = _IDLE_RECHECK_SECONDS
            elif pending["retry_at"] > time.time():
                pause = min(pending["retry_at"] - time.time(), _SCOPE_INDEX_RETRY_SECONDS)
            elif pending["family_scope"] is not None:
                now = time.monotonic()
                with _write(self.vault_root, deadline=now + _SCOPE_INDEX_LOCK_SECONDS,
                            work_deadline=now + _SCOPE_INDEX_LOCK_SECONDS + _SCOPE_BATCH_SECONDS) as conn:
                    write_intake_access.advance_legacy_alias(conn, pending["access_scope"])
            else:
                recorded = json.loads(pending["principal"])
                try:
                    deadline = time.monotonic() + _SCOPE_ALIAS_SECONDS
                    status, family = request_budget.bounded_blocking_call(
                        lambda: auth_sessions.legacy_receipt_family(restore_principal(recorded)),
                        remaining=lambda: deadline - time.monotonic(), slots=self._scope_alias_worker, wait_for_slot=False,
                    )
                except TimeoutError:
                    status, family = auth_sessions.OriginLogin.UNREADABLE, None
                retry = time.time() + _SCOPE_INDEX_RETRY_SECONDS if status is auth_sessions.OriginLogin.UNREADABLE else None
                now = time.monotonic()
                with _write(self.vault_root, deadline=now + _SCOPE_INDEX_LOCK_SECONDS,
                            work_deadline=now + _SCOPE_INDEX_LOCK_SECONDS + _SCOPE_BATCH_SECONDS) as conn:
                    write_intake_access.settle_legacy_alias(conn, recorded, family, retry_at=retry)
        except FileNotFoundError:
            pause = _IDLE_RECHECK_SECONDS
        except Exception:  # noqa: BLE001 - unreadable alias work must not stop the save drainer
            log.debug("write intake could not derive a historic receipt alias", exc_info=True)
            pause = _SCOPE_INDEX_RETRY_SECONDS
        with self._condition:
            if seen != self._origin_revision:
                pause = _SCOPE_BATCH_INTERVAL
            self._scope_alias_check_at = time.monotonic() + max(pause, _SCOPE_BATCH_INTERVAL)
            self._condition.notify_all()
        return max(pause, _SCOPE_BATCH_INTERVAL)

    def _drain_one(self) -> float | None:
        """Apply the next login's save if one is due.

        Return seconds to wait, ``inf`` when nothing is open, or None to go again at once.
        A drain pass with nothing open only reads the store.
        """
        if self.backlog() == 0:
            self._refresh_open()
            if self.backlog() == 0:
                return math.inf
        claimed = _with_store_retry(lambda: _claim_head(self.vault_root))
        if claimed is None:
            self._refresh_open()
            return math.inf
        if isinstance(claimed, float):
            return claimed
        _apply(self.vault_root, claimed, stop=self._stop, head_wait=self._head_wait)
        self._refresh_open()
        return None


def _login_revoked(*, unverified: bool, claimed: bool = False) -> dict[str, Any]:
    """The refusal of a queued save whose login ended before it ran: the queue committed nothing.

    `claimed`: the save has a claim that nobody could read or that is open, so an earlier send may have landed.
    """
    return {
        "code": LOGIN_REVOKED,
        "message": ("the service could not verify the login that sent this save when it arrived, and found "
                    "the login not valid before the save ran, so it did not apply it" if unverified
                    else "the login that sent this save has ended, so the service did not apply it")
                   + (f", and {_EARLIER_SEND_UNKNOWN}" if claimed else ""),
        "remediation": ("Sign in again and read the target. If the save is not there, send it again with its arguments "
                        "below." if claimed else "Sign in again and send the save again with its arguments below."),
        "committed": None if claimed else False,
    }


def replay_identity(intake_id: str, generation: int | None) -> str:
    return f"intake:{intake_id}" if not generation else f"intake:{intake_id}:{generation}"


def internal_replay(vault_root: Path | None, command: str, key: str | None) -> _Replay | None:
    replay = _REPLAY.get()
    if (replay is not None and replay.vault_root == vault_root and replay.claim.command == command
            and key == replay_identity(replay.claim.id, replay.claim.generation)):
        return replay
    return None


def _decoded(
    row: sqlite3.Row,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
    arguments = json.loads(row["arguments"])
    principal = json.loads(row["principal"])
    surface = json.loads(row["surface"]) if row["surface"] else None
    inputs = json.loads(row["input_manifest"]) if "input_manifest" in row.keys() and row["input_manifest"] else None
    if not isinstance(arguments, dict) or not isinstance(principal, dict) or not (
        surface is None or isinstance(surface, dict)
    ):
        raise ValueError("a stored queued save is not a JSON object")
    if inputs is not None and (row["command"] != "capture_source" or not isinstance(inputs, dict)):
        raise ValueError("a stored intake attachment manifest does not belong to this save")
    return arguments, principal, surface, inputs


def _progress(row: sqlite3.Row) -> dict[str, Any] | None:
    # An open attached Source row keeps the files that an earlier replay stored in `outcome`; settlement overwrites it.
    try:
        progress = json.loads(row["outcome"]) if row["outcome"] else None
    except ValueError:
        return None
    return progress if isinstance(progress, dict) else None


def _unproved_replay_effect(save: str = "queued save") -> OpError:
    help_text = "Check the original effect before submitting a new save."
    return OpError(
        write_intake_access.UNKNOWN_EFFECT, f"the service could not prove the {save}'s commit outcome",
        help_text,
        details={"status": "uncertain", "committed": None},
    )


#: The partial index of open saves by their declared effect (`turn_effect`).
_TURN_EFFECT_INDEX = "intake_open_effect"
#: The one effect that a later save of another login may run before: an append neither creates what a later save
#: could name nor changes what an earlier save expects. The values are `operation_entries.EffectKind`, a closed set.
_OVERTAKEN_EFFECT = "append"
#: The effects of a save that may run before earlier appends of other logins: it changes nothing they expect.
_OVERTAKING_EFFECTS = frozenset({_OVERTAKEN_EFFECT, "create"})  # nosemgrep: ep-word-set -- values of the closed EffectKind schema enum.
#: A claim's verdict on a login head whose row it ended failed: read that login's head again.
_ENDED = object()
#: Per vault: the login whose save the drainer claimed last. The next claim starts after it.
_TURN_AFTER: dict[Path, str] = {}


def _add_turn_effect(conn: sqlite3.Connection) -> bool:
    """Give the store the turn-effect column and its index, in the caller's write transaction; True once present.

    Rows written before the column have none, so they keep strict order with every other login's saves.
    """
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = ?",
                    (_TURN_EFFECT_INDEX,)).fetchone() is not None:
        return True
    if "turn_effect" not in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}:
        conn.execute("ALTER TABLE intake ADD COLUMN turn_effect TEXT")
    # Literal states: SQLite uses a partial index only for a query that repeats its predicate.
    conn.execute(f"CREATE INDEX {_TURN_EFFECT_INDEX} ON intake(turn_effect, seq) "
                 "WHERE state IN ('queued', 'applying')")
    return True


def turn_effect(command: Any, arguments: Mapping[str, Any]) -> str | None:
    """The effect that the save's operation entry declares (`Custody.effect`), which orders it against other logins.

    Read from the registry and the arguments alone, because acceptance runs inside the caller's answer budget. None
    when the operation declares no custody: such a save keeps strict order. A save that may change a declaration
    (`may_change_declaration`), such as an append that creates a collection or adds a field, counts as an update: a
    later save of another login may name what it declares. So does an append that pins its container's version
    (`Custody.pins`): another login's append there would make it refuse as stale.

    A row's privacy label is the one field that an append may bring and stay an append (`_brings_its_label_alone`).
    """
    from .commands import save_custody

    try:
        custody = save_custody(command, arguments)
    except Exception:  # noqa: BLE001 - a save whose effect cannot be read keeps strict order
        log.debug("write intake could not read a %s save's effect", getattr(command, "name", command), exc_info=True)
        return None
    if custody is None:
        return None
    if custody.pinned(arguments) or _leans_on_the_label_field(custody, arguments):
        return "update"
    if may_change_declaration(command, arguments) and not _brings_its_label_alone(custody, arguments):
        return "update"
    return custody.effect


def _row_label(custody: Any, arguments: Mapping[str, Any]) -> tuple[bool, Any]:
    """Whether a new row carries the field of its privacy label, and the value there."""
    from . import sensitivity_classes

    item = arguments.get(custody.values) if custody.values else None
    has = isinstance(item, Mapping) and sensitivity_classes.FIELD in item
    return has, item[sensitivity_classes.FIELD] if has else None


def _brings_its_label_alone(custody: Any, arguments: Mapping[str, Any]) -> bool:
    """Whether an append declares the field of its row's privacy label and nothing else.

    Any two rows of any two logins then end the same in either order. Every such append declares the same optional
    list, whichever comes first, a row without the label is valid with the field and without it, and an append that
    carries the label without declaring it keeps strict order (`_leans_on_the_label_field`).
    """
    from . import operation_entries, sensitivity_classes

    declared = {name for name in operation_entries.DECLARATION_FIELDS if arguments.get(name) is not None}
    _has, label = _row_label(custody, arguments)
    return (custody.effect == _OVERTAKEN_EFFECT and declared == {"new_fields"}
            and arguments["new_fields"] == [sensitivity_classes.FIELD]
            and isinstance(label, list) and all(isinstance(key, str) for key in label))


def _leans_on_the_label_field(custody: Any, arguments: Mapping[str, Any]) -> bool:
    """Whether an append saves only where an earlier save declared the field of its row's privacy label.

    A held row that it resumes may carry the label, and its values cannot be read here.
    """
    from . import sensitivity_classes

    if custody.effect != _OVERTAKEN_EFFECT or custody.values is None:
        return False
    names = arguments.get("new_fields")
    return (_row_label(custody, arguments)[0] or arguments.get("held") is not None) and not (
        isinstance(names, list) and sensitivity_classes.FIELD in names)


def _claim_head(vault_root: Path) -> _Claim | float | None:
    """Claim the next save to apply. A float is the wait until one is due; None means nothing is open.

    Logins take turns: the claim visits the logins that have open saves in key order after the login it
    claimed last (`_TURN_AFTER`), and claims the first login head that is due and not held. A login head is that
    login's oldest open save, so a login's own saves keep their order. A head is held while it is in back-off,
    while the request that its receipt answers still runs here, while its refusal lookup has not answered, or
    while it may not run before an earlier open save of another login (`_held_by_order`). Every claim reads index
    entries per open login, never the backlog.

    A save left applying by a live other process is that process's, and holds every claim, so two processes never
    replay at once. Until the receipt-scope index is ready, saves apply in acceptance order across every login.
    A row that does not decode keeps its arguments and the claim moves on. An earlier commit marker preserves its
    unresolved effect. A save whose retained-refusal lookup keeps failing ends failed the same way.
    """
    mine, state_dir = _owner_identity()
    now = time.time()
    ended: list[tuple[str | None, str, float | None]] = []
    claimed: _Claim | float | None = None
    try:
        with _write(vault_root) as conn:
            claimed = _claim_in(conn, vault_root, mine, state_dir, now, _TURN_AFTER.get(vault_root), ended)
    except FileNotFoundError:
        return None
    for origin, intake_id, expiry in ended:
        _note_finished(vault_root, origin, intake_id, expiry, state=FAILED)
    if ended:
        _note_failed(vault_root)
    return claimed


def _claim_in(
    conn: sqlite3.Connection, vault_root: Path, mine: str, state_dir: Path, now: float, turn_after: str | None,
    ended: list[tuple[str | None, str, float | None]],
) -> _Claim | float | None:
    for row in conn.execute("SELECT owner FROM intake INDEXED BY intake_state WHERE state = ?", (APPLYING,)):
        if row["owner"] != mine and _owner_alive(row["owner"], mine, state_dir):
            return _OTHER_OWNER_POLL_SECONDS
    _add_turn_effect(conn)
    if not write_intake_access.indexed(conn):
        while True:
            row = conn.execute(
                "SELECT * FROM intake WHERE state IN (?, ?) ORDER BY seq LIMIT 1", _OPEN_STATES
            ).fetchone()
            if row is None:
                return None
            verdict = _claim_row(conn, vault_root, row, mine, now, ended)
            if verdict is not _ENDED:
                return verdict
    wait: float | None = None
    visited: set[str] = set()
    scope = _next_open_login(conn, turn_after)
    while scope is not None and scope not in visited:
        row = _login_head(conn, scope)
        if row is None:
            visited.add(scope)
        elif _held_by_order(conn, row):
            visited.add(scope)
            # Untimed: the save that holds it applies on its own login's turn.
            wait = _OTHER_OWNER_POLL_SECONDS if wait is None else wait
        else:
            verdict = _claim_row(conn, vault_root, row, mine, now, ended)
            if verdict is _ENDED:
                continue
            if isinstance(verdict, _Claim):
                _TURN_AFTER[vault_root] = scope
                return verdict
            visited.add(scope)
            wait = verdict if wait is None else min(wait, verdict)
        scope = _next_open_login(conn, scope)
    # The oldest open save is never held by order, so a store with open saves has a timed wait.
    return wait


def _next_open_login(conn: sqlite3.Connection, after: str | None) -> str | None:
    """The next login with an open save in key order after `after`, wrapping round; one index seek."""
    # Literal states: SQLite uses the partial open-age index only for its own predicate.
    seek = ("SELECT receipt_scope FROM intake_scoped_receipts INDEXED BY intake_receipt_open_age "
            "WHERE state IN ('queued', 'applying') {} ORDER BY receipt_scope LIMIT 1")
    if after is not None:
        row = conn.execute(seek.format("AND receipt_scope > ?"), (after,)).fetchone()
        if row is not None:
            return row[0]
    row = conn.execute(seek.format("")).fetchone()
    return None if row is None else row[0]


def _login_head(conn: sqlite3.Connection, scope: str) -> sqlite3.Row | None:
    """The oldest open save of one login: one seek per open state on the scope index."""
    heads = [conn.execute(
        "SELECT seq FROM intake_scoped_receipts INDEXED BY intake_receipt_scope "
        "WHERE receipt_scope = ? AND state = ? ORDER BY seq LIMIT 1", (scope, state),
    ).fetchone() for state in _OPEN_STATES]
    seqs = [head[0] for head in heads if head is not None]
    return conn.execute("SELECT * FROM intake WHERE seq = ?", (min(seqs),)).fetchone() if seqs else None


def _held_by_order(conn: sqlite3.Connection, head: sqlite3.Row) -> bool:
    """Whether this login head may not run before the earlier open saves of other logins.

    It may only when it is itself an append or a create, and every earlier open save is an append. A create could
    make a page that a later save names, and an update, or a save of unknown effect, could change what an earlier
    save expects or could depend on one. The head is its login's oldest open save, so every earlier open save
    belongs to another login. Each check is one seek.
    """
    from .operation_entries import EffectKind

    if head["turn_effect"] not in _OVERTAKING_EFFECTS:
        earlier = conn.execute("SELECT 1 FROM intake INDEXED BY intake_state "
                               "WHERE state IN ('queued', 'applying') AND seq < ? LIMIT 1", (head["seq"],))
        return earlier.fetchone() is not None
    for effect in (None, *(kind for kind in get_args(EffectKind) if kind != _OVERTAKEN_EFFECT)):
        match = "turn_effect = ?" if effect is not None else "turn_effect IS NULL"
        earlier = conn.execute(
            f"SELECT 1 FROM intake INDEXED BY {_TURN_EFFECT_INDEX} "
            f"WHERE {match} AND seq < ? AND state IN ('queued', 'applying') LIMIT 1",
            (*((effect,) if effect is not None else ()), head["seq"]),
        )
        if earlier.fetchone() is not None:
            return True
    return False


def _claim_row(
    conn: sqlite3.Connection, vault_root: Path, row: sqlite3.Row, mine: str, now: float,
    ended: list[tuple[str | None, str, float | None]],
) -> _Claim | float | object:
    """Claim one login head: the claim, the wait while it is held, or `_ENDED` when the row was ended failed."""
    if _receipt_request_runs(row["id"]):
        # The request that this receipt answers for still runs here and settles it (`OpenReceipt`).
        return _RUNNING_RECEIPT_POLL_SECONDS
    if row["state"] == QUEUED and row["next_attempt_at"] > now:
        return max(0.05, row["next_attempt_at"] - now)
    try:
        arguments, principal, surface, inputs = _decoded(row)
        page_keys = write_intake_bound_target.load(row)
    except (TypeError, ValueError) as error:
        log.warning("write intake save %s does not decode", row["id"], exc_info=True)
        failure = (_unproved_replay_effect().as_public_dict() if row["commit_reached"]
                   else {"code": "INTERNAL", "message": type(error).__name__})
        expiry = conn.execute(
            "UPDATE intake SET state = ?, owner = NULL, error_code = ?, error = ?, updated_at = ?, "
            "finished_at = ? WHERE id = ? "
            f"RETURNING {write_intake_access.retry_deadline_sql()}",
            (FAILED, failure["code"], _json(failure), now, now, row["id"]),
        ).fetchone()[0]
        ended.append((row["origin"], row["id"], expiry))
        return _ENDED
    generation = int(row["generation"])
    if row["state"] == APPLYING and not row["commit_reached"]:
        # No attempt under this replay identity reached the commit gate, so none wrote a
        # canonical byte. The attempt that left the row applying may still hold the
        # identity pending under a dead owner, which the idempotency store keeps as
        # outcome-unknown for good; a fresh identity replays the save instead of leaving
        # it stuck. `commit_reached` is sticky per identity, so an identity that ever
        # reached its commit (and so may have committed) is never abandoned this way.
        # An attempt that stopped after its refusal was retained keeps the identity, so
        # the replay reports that refusal instead of running the save again.
        try:
            retained = _retained_refusal(vault_root, row["id"], generation)
        except (OSError, sqlite3.Error, RuntimeError, OpError):
            log.warning("write intake could not check save %s for a retained refusal", row["id"], exc_info=True)
            if not _refusal_lookup_keeps_failing(vault_root, row["id"], generation):
                return _OTHER_OWNER_POLL_SECONDS
            ended.append(_end_unchecked_save(conn, row, now))
            return _ENDED
        if retained is None:
            return _OTHER_OWNER_POLL_SECONDS
        _refusal_lookup_answered(vault_root, row["id"], generation)
        if not retained:
            generation += 1
    conn.execute(
        "UPDATE intake SET state = ?, owner = ?, attempts = attempts + 1, updated_at = ?, "
        "commit_reached = CASE WHEN generation = ? THEN commit_reached ELSE 0 END, "
        "generation = ? WHERE id = ?",
        (APPLYING, mine, now, generation, generation, row["id"]),
    )
    return _Claim(
        id=row["id"],
        command=row["command"],
        arguments=arguments,
        principal=principal,
        surface=surface,
        attempts=int(row["attempts"]) + 1,
        generation=generation,
        origin=row["origin"],
        origin_ttl=row["origin_ttl"],
        commit_reached=bool(row["commit_reached"]) and generation == row["generation"],
        inputs=inputs,
        replay_key=row["replay_key"] if "replay_key" in row.keys() else None,
        replay_digest=row["replay_digest"] if "replay_digest" in row.keys() else None,
        runs_through_claim="replay_runs" in row.keys() and bool(row["replay_runs"]) and row["replay_key"] is not None,
        accepted_at=row["accepted_at"],
        progress=_progress(row) if inputs is not None else None,
        requeued_refusal=row["error_code"] if row["state"] == QUEUED and not row["commit_reached"] else None,
        unverified="unverified_login" in row.keys() and row["unverified_login"] is not None,
        page_keys=page_keys,
    )


def command_named(name: str) -> Any:
    from .commands import PRODUCT_COMMANDS

    for command in PRODUCT_COMMANDS:
        if command.name == name:
            return command
    return None


def _apply(
    vault_root: Path, claim: _Claim, *, stop: threading.Event | None = None, head_wait: _HeadWait | None = None,
) -> None:
    """Replay one claimed save in a fresh context and record its outcome."""
    contextvars.Context().run(_apply_in_context, vault_root, claim, stop, head_wait)


def _apply_in_context(
    vault_root: Path, claim: _Claim, stop: threading.Event | None = None, head_wait: _HeadWait | None = None,
) -> None:
    from . import write_intake_kept, write_intake_redeem
    from .mutation_terminal import whole_landing

    outcome = _replay(vault_root, claim, stop=stop)
    requeued = False
    if outcome[0] == APPLIED and (busy := _busy_source_files(claim, outcome[1])):
        progress = _source_progress(outcome[1], busy, _RETRYING_FILE_REASON)
        requeued = _with_store_retry(lambda: _requeue_source_rest(vault_root, claim, progress, head_wait=head_wait))
        if not requeued:
            cause = outcome[1]["files"][busy[0]].get("code") or "MUTATION_BUSY"
            _with_store_retry(lambda: _give_up_source_rest(vault_root, claim, outcome[1], busy, cause))
    elif outcome[0] == APPLIED:
        result = outcome[1]
        custody, files = write_intake_kept.save_requirements(command_named(claim.command), claim.arguments)
        if whole_landing(custody, result, committed=True, full_reply=True, files=files):
            _with_store_retry(lambda: _finish_applied(vault_root, claim, result))
            _prune_applied(vault_root)
        else:
            incomplete = write_intake_redeem.incomplete_save(
                claim.arguments, result, attached_source=claim.inputs is not None,
            ) or write_intake_redeem.lost_reply()
            _with_store_retry(lambda: _finish_failed(vault_root, claim, INCOMPLETE_SAVE, incomplete, effect_proved=True))
    elif outcome[0] == QUEUED:
        proved_no_effect = len(outcome) == 3 and outcome[2] is True
        requeued = _with_store_retry(lambda: _requeue(vault_root, claim, outcome[1], head_wait=head_wait,
                                                      proved_no_effect=proved_no_effect))
        if not requeued:
            _with_store_retry(lambda: _finish_gave_up(vault_root, claim, outcome[1], proved_no_effect=proved_no_effect))
    elif claim.progress is not None and not isinstance(outcome[2].get("files"), list):
        _with_store_retry(lambda: _finish_failed_pass(vault_root, claim, outcome))
    else:
        _with_store_retry(lambda: _finish_failed(vault_root, claim, *outcome[1:]))
    if head_wait is not None and not requeued:
        head_wait.forget(claim)


def _finish_failed_pass(vault_root: Path, claim: _Claim, outcome: tuple[Any, ...]) -> None:
    """Settle a later pass of a partly stored batch that failed as a whole, naming each file."""
    status = write_intake_access.failure_commit_status(outcome[2])
    # Earlier passes proved the files they stored. This pass wrote nothing when it rolled back, says it committed
    # nothing, or recorded its own refusal without its commit gate marking it; a refusal that leaves `committed`
    # out is common, so the gate's marker, not that field, decides.
    proved = status is False or (len(outcome) > 3 and (
        bool(outcome[3]) or (status is None and not _commit_marked(vault_root, claim))))
    _finish_failed(vault_root, claim, *_failed_with_progress(claim, outcome[1], outcome[2], proved=proved),
                   *outcome[3:], effect_proved=proved)


def _commit_marked(vault_root: Path, claim: _Claim) -> bool:
    """Whether the claim's current attempt reached its commit gate, from the marker the gate wrote.

    The gate refuses to mark a closed replay, so once the replay returned the marker is final.
    """
    with _store(vault_root, mode="read") as conn:
        marker = conn.execute("SELECT commit_reached FROM intake WHERE id = ? AND generation = ?",
                              (claim.id, claim.generation)).fetchone()
    return claim.commit_reached if marker is None else bool(marker["commit_reached"])


def _busy_source_files(claim: _Claim, result: Any) -> list[int]:
    """The positions of kept files that the boundary refused in a Source reply that names every requested file."""
    if claim.inputs is None or not isinstance(result, Mapping):
        return []
    requested, files = claim.arguments.get("files"), result.get("files")
    if not isinstance(requested, list) or not isinstance(files, list) or len(files) != len(requested) or not all(
        isinstance(file, Mapping) for file in files
    ):
        return []
    kept = {item.get("index") for item in claim.inputs.get("files", ()) if isinstance(item, Mapping)}
    return [index for index, file in enumerate(files)
            if index in kept and file.get("outcome") == "failed" and file.get("code") in ACCEPTED_REFUSALS]


def _source_progress(
    result: Mapping[str, Any], busy: Sequence[int], reason: str, code: str | None = None,
) -> dict[str, Any]:
    """The bounded Source reply whose busy files name what happens to them now."""
    progress = _bounded_outcome(result, attached_source=True)
    files = [dict(file) for file in progress["files"]]
    for index in busy:
        files[index]["reason"] = reason
        if code is not None:
            files[index]["code"] = code
    return {**progress, "files": files}


def _requeue_source_rest(
    vault_root: Path, claim: _Claim, progress: Mapping[str, Any], *, head_wait: _HeadWait | None = None,
) -> bool:
    """Queue the busy files of a partly stored batch under a new identity; False once the head wait has passed.

    The stored files' identity is settled and their outcomes ride on the row, so the next replay commits only the
    refused files and never writes a second Source for a stored one. The head wait counts as `_requeue` counts it
    and follows the save into the new generation, so the batch's partial passes share one wait.
    """
    if head_wait is not None and head_wait.held_for(claim) >= head_wait_seconds():
        return False
    delay = min(MAX_BACKOFF_SECONDS, FIRST_BACKOFF_SECONDS * 2 ** max(0, claim.attempts - 1))
    now = time.time()
    with _write(vault_root) as conn:
        # A replay key named the identity that just settled; the rest replays under the row's own next identity.
        settled_key = ", replay_key = NULL, replay_digest = NULL" if claim.replay_key is not None else ""
        moved = conn.execute(
            "UPDATE intake SET state = ?, owner = NULL, updated_at = ?, next_attempt_at = ?, error_code = ?, "
            f"outcome = ?, generation = generation + 1, commit_reached = 0{settled_key} "
            "WHERE id = ? AND state = ? AND generation = ?",
            (QUEUED, now, now + delay, "MUTATION_BUSY", _report_json(dict(progress)), claim.id, APPLYING,
             claim.generation),
        ).rowcount
    if moved and head_wait is not None:
        head_wait.follow(claim, claim.generation + 1)
    return True


def told_by_name(done: str, command: Any, arguments: Mapping[str, Any]) -> str | None:
    """What was ``done``, for a save whose reply is lost, by the name that its caller gave it (`_stored_title`).

    That name is how the caller finds what the answer cannot show. None for a save without one.
    """
    title = _stored_title(arguments, command)
    return None if title is None else (f"{done}: {title}. Its reply was not recorded, so this answer cannot show what was saved. "
                                       "Look it up by that name to check")


def saved_without_reply(command: Any = None, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The reply for a save that committed after its result was lost (`writer_lease._PostCommitOutcomeUncertain`)."""
    told = None if command is None or arguments is None else told_by_name("Saved", command, arguments)
    return {
        "user_summary": "Saved. Its reply was not recorded, so this answer cannot show the saved page." if told is None
                        else f"{told}.",
        "committed": True,
        "mutated": True,
        "reply_recorded": False,
    }


def _incomplete_save(
    arguments: Mapping[str, Any], result: Any, *, attached_source: bool = False,
) -> dict[str, Any] | None:
    """The failure of an applied save whose reply names rows or files it did not apply, else None.

    Such a save fails with its arguments kept; settling it `applied` would drop the content it did not save.
    The reply's `unapplied` stays in the failure when the rest of the reply outgrows the receipt budget.
    """
    from .mutation_terminal import unapplied_projection

    unapplied = unapplied_projection(result.get("unapplied")) if isinstance(result, Mapping) else None
    if unapplied is None:
        return None
    outcome = _bounded_outcome(result, attached_source=attached_source)
    lost = unapplied["count"]
    if (files := _stored_files(result)) is not None:
        stored, total = files
        kept = " Dismiss this receipt to free the copies it keeps." if attached_source else ""
        return {**outcome, "code": INCOMPLETE_SAVE,
                "message": f"the service stored {stored} of {total} files; {lost} failed",
                "remediation": f"Fix what each failed file's refusal names and send only those files again.{kept}",
                "committed": stored > 0, "unapplied": unapplied}
    rows = arguments.get("rows")
    total = len(rows) if isinstance(rows, list) else lost
    left_out = f"{lost} of {total} rows {'was' if lost == 1 else 'were'} not saved"
    if result.get("committed") is True:
        return {**outcome, "code": INCOMPLETE_SAVE, "message": left_out,
                # A row left out can be one that was refused or one that was never tried, which needs only a resend.
                "remediation": ("Send again only the rows that `unapplied` names, first fixing any that its row "
                                "outcome refused."),
                "committed": True, "unapplied": unapplied}
    return {**outcome, "code": INCOMPLETE_SAVE, "message": f"nothing was saved; {left_out}",
            "remediation": "Fix the rejected rows that `unapplied` names, using each row's outcome, and send the save again.",
            "committed": result.get("committed") if type(result.get("committed")) is bool else None,
            "unapplied": unapplied}


#: The refusal of a Source whose every file failed before any commit: nothing of it is stored.
NO_FILE_STORED = "SOURCE_ATTACHMENTS_FAILED"
#: Failures of a file whose earlier copy could not be checked: its original may be stored already.
_EARLIER_COPY_UNCHECKED = ("ADOPTION_REPLAY_UNVERIFIABLE", "IMPORT_RECEIPT_UNAVAILABLE")


def all_source_files_failed(command: str, arguments: Mapping[str, Any], result: Any) -> bool:
    """Only a complete per-file refusal proves that this Source saved no supplied file.

    A file whose earlier copy could not be checked gives no such proof.
    """
    if command != "capture_source" or not isinstance(result, Mapping):
        return False
    requested, files, summary = arguments.get("files"), result.get("files"), result.get("summary")
    return (isinstance(requested, list) and isinstance(files, list) and isinstance(summary, Mapping)
            and 0 < len(requested) == len(files) == summary.get("failed")
            and summary.get("stored") == 0 and not summary.get("already_stored")
            and all(isinstance(file, Mapping) and file.get("outcome") == "failed"
                    and file.get("code") not in _EARLIER_COPY_UNCHECKED for file in files))


def no_source_file_stored(result: Mapping[str, Any], *, commit_reached: bool) -> dict[str, Any]:
    """The refusal of a Source whose every file failed, for the queue and for a redeem of a kept save alike."""
    from .write_intake_inputs import compact_source_outcome

    code = "MUTATION_OUTCOME_UNKNOWN" if commit_reached else NO_FILE_STORED
    # A compact reply carries the message and not the rows, so the message says why.
    reasons = "; ".join(dict.fromkeys(str(file.get("reason"))[:120] for file in result["files"] if file.get("reason")))
    return {
        "code": code,
        "message": ("the service could not prove which attachments were stored" if commit_reached
                    else f"no supplied attachment was stored{f': {reasons[:300]}' if reasons else ''}"),
        "remediation": ("Check the saved Source before retrying." if commit_reached else
                        "Check the file refusals before retrying. For an expired link, obtain a fresh one."),
        "committed": None if commit_reached else False,
        **compact_source_outcome(result),
    }


def refuse_redeem_without_a_file(files: Any, result: Mapping[str, Any]) -> None:
    """Refuse a redeemed Source whose every file failed, from inside its call and before any commit.

    A refusal leaves no recorded answer under the redeem's key, so the same redeem runs again and fetches the files.
    A save whose files a repeat would not find again (a protected one) gets no such second run, and neither does a row
    that an earlier redeem saved in part: a repeat could store a file twice.
    """
    redeem = _REDEEM.get()
    if (redeem is None or redeem.commit_reached or redeem.after_a_part or not redeem.finds_copies
            or not all_source_files_failed("capture_source", {"files": files}, result)):
        return
    refusal = no_source_file_stored(result, commit_reached=False)
    raise OpError(refusal.pop("code"), refusal.pop("message"), refusal.pop("remediation"), details=refusal)


def _awaits_vocabulary_decision(result: Any) -> dict[str, Any] | None:
    """The refusal of a save that asked for a vocabulary decision and wrote nothing, else None.

    A direct caller reads the question in the reply. A queued save has no reader, so settling it `applied` would report a
    save that never happened and drop its text.
    """
    if not isinstance(result, Mapping) or result.get("mutated") is not False or "vocabulary_preparation" not in result:
        return None
    preparation = result["vocabulary_preparation"]
    requested = preparation.get("requested") if isinstance(preparation, Mapping) else None
    family = preparation.get("family") if isinstance(preparation, Mapping) else None
    term = f"the {family} {requested!r}" if family and requested else "a new term"
    deferred = result.get("vocabulary_decision") == "deferred"  # its answer holds no candidates and no fingerprint
    return {
        "code": "VOCABULARY_DECISION_REQUIRED",
        "message": f"nothing was saved: {term} " + ("was put off" if deferred else "is new and close to existing ones"),
        "remediation": "Send the save again with an existing term, or without `vocabulary_decision` to get the choices."
                       if deferred else
                       "Send the save again with an existing term from `vocabulary_preparation.candidates`, or answer with "
                       "`vocabulary_decision` and its `evidence_fingerprint`.",
        "committed": False,
        "vocabulary_preparation": preparation,
    }


def _replay(vault_root: Path, claim: _Claim, *, stop: threading.Event | None = None) -> tuple[Any, ...]:
    """Run one replay and return its outcome, including any proved rollback.

    Every step from the command lookup to the dispatcher sits in one try, so any error ends
    in a recorded outcome and the row never stays applying behind the queue.
    """
    from . import auth_sessions, cli_ops, mutation_journal
    from .writer_lease import StoredRefusal, result_lost

    replay = _Replay(vault_root, claim, commit_reached=claim.commit_reached, stop=stop)
    token = _REPLAY.set(replay)
    stack = ExitStack()
    try:
        command = command_named(claim.command)
        if command is None:
            raise OpError("INTAKE_COMMAND_UNKNOWN", f"no command named {claim.command}",
                          "Send the save again through a current tool.")
        principal = stack.enter_context(replay_scope(claim.principal))
        login = auth_sessions.background_login_state(principal)
        if login is auth_sessions.OriginLogin.UNREADABLE:
            return (QUEUED, LOGIN_UNREADABLE)
        if login is auth_sessions.OriginLogin.NOT_VALID:
            if claim.commit_reached:
                raise _unproved_replay_effect()
            return (FAILED, LOGIN_REVOKED, _login_revoked(unverified=claim.unverified, claimed=claim.replay_key is not None))
        descriptor = restore_surface(claim.surface, command.name)
        if command.needs_schema:
            from . import schema as schema_module

            injected: tuple[Any, ...] = (vault_root, schema_module.load_source_schema(vault_root))
        else:
            injected = (vault_root,)
        if claim.inputs is not None:
            from .write_intake_inputs import remaining_attempt, source_attempt

            stack.enter_context(source_attempt(vault_root, remaining_attempt(claim.inputs, claim.progress)))
        try:
            replay.conn = stack.enter_context(_store(vault_root, mode="write"))
        except Exception:  # noqa: BLE001 - without its marker connection the replay waits for the next pass
            log.warning("write intake could not open its store for the replay of %s", claim.id, exc_info=True)
            return (QUEUED, "MUTATION_BUSY")
        result = invoke_in_background(
            principal,
            descriptor,
            command,
            *injected,
            idempotency_key=replay_identity(claim.id, claim.generation),
            public_idempotency_key=None,
            idempotency_principal_scope=principal.audience_id,
            # Receipts require a UUID request id; one per attempt, derived from the save.
            mutation_request_id=str(uuid.uuid5(_REQUEST_NAMESPACE, f"{claim.id}:{claim.attempts}")),
            **claim.arguments,
        )
        if (undecided := _awaits_vocabulary_decision(result)) is not None:
            return (FAILED, undecided["code"], undecided)
        if all_source_files_failed(claim.command, claim.arguments, result):
            refusal = no_source_file_stored(result, commit_reached=replay.commit_reached)
            return (FAILED, refusal["code"], refusal)
    except Exception as error:  # noqa: BLE001 - every replay ends in a recorded outcome
        if result_lost(error):
            # The claim recorded the commit after its result was lost; no retry can recover that result.
            return (APPLIED, saved_without_reply(command, claim.arguments))
        refusal = cli_ops.public_refusal(error)
        code = str(refusal.get("code")) if refusal else "INTERNAL"
        proved_retry = replay.proved_retry_refusal is not None and any(
            cause is replay.proved_retry_refusal for cause in mutation_journal._causes(error)
        )
        if code in RETRY_REFUSALS:
            if code in UNCERTAIN_REFUSALS:
                # Before the replay closes: its work may still commit late, and must find the mark.
                _mark_uncertain(replay)
            elif proved_retry:
                return (QUEUED, code, True)
            return (QUEUED, code)
        if (
            stop is not None and stop.is_set() and refusal is not None
            and refusal.get("committed") is False and refusal.get("status") == "retryable"
        ):
            # The stop ended a wait the save needed, such as episode reference re-planning: the
            # refusal proves nothing committed, so the save stays queued for the next process.
            return (QUEUED, code, proved_retry)
        # A stored refusal states what its first attempt left: that attempt refused before any commit.
        rolled_back = isinstance(error, StoredRefusal) or (
            (not claim.commit_reached or replay.reclaimed_refusal) and replay.rolled_back_error is error
        )
        reported_commit = write_intake_access.failure_commit_status(refusal) is True
        cleanup_failure = code == write_intake_access.COMMITTED_FAILURE_CODE
        commit_proved = reported_commit and (not cleanup_failure or replay.requested_commit_confirmed)
        unproved_cleanup = cleanup_failure and reported_commit and not commit_proved
        if unproved_cleanup or (replay.commit_reached and not rolled_back and not commit_proved):
            if not unproved_cleanup and (
                retained := _retained_refusal_payload(vault_root, claim.id, claim.generation)
            ) is not None:
                # The commit gate marks an attempt before validation, so the marker alone proves nothing. The
                # refusal stored for this receipt and generation was raised before any effect: the save failed.
                # Kept beside the record writer's definite rejection (`rolled_back_error`), which only a record
                # save raises: every other kind that marks its gate first and then refuses ends failed here.
                return (FAILED, str(retained["code"]), retained, True)
            # A prerequisite or pre-dispatch failure cannot prove the requested write committed.
            unknown = _unproved_replay_effect()
            public = unknown.as_public_dict()
            if unproved_cleanup:
                public["diagnostics"] = {"recorded_refusal": refusal}
            return (FAILED, unknown.code, public)
        if refusal is None:
            log.warning("write intake replay of %s failed", claim.command, exc_info=True)
            refusal = {"code": "INTERNAL", "message": type(error).__name__}
        elif refusal.get("committed") is None and (rolled_back or not replay.commit_reached):
            # A "CODE: reason" refusal carries no commit state. It rolled back, or its replay never reached the
            # commit gate, so the stored failure says that nothing was written.
            refusal = {**refusal, "committed": False}
        return (FAILED, code, refusal, rolled_back, cleanup_failure and commit_proved)
    finally:
        with replay.lock:
            replay.closed = True
            stack.close()
        _REPLAY.reset(token)
    return (APPLIED, result)


@contextmanager
def _nothing() -> Iterator[None]:
    yield


_REPLAYED_LOGIN: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "exomem_replayed_login", default=None
)


@contextmanager
def replay_scope(record: Mapping[str, Any]) -> Iterator[Any]:
    """Restore a stored save's principal for its replay, with the login that its request proved.

    A replay has no verifier, so `auth_sessions.current_receipt_family` finds no login family.
    The record's `receipt_family` keeps the save on its login's connection
    (`collection_store.runtime._request_connection`); a record from before receipt families has
    none, so its replay keys on its origin session. The write intake's replay and the import filer
    both restore through here, so neither restores without the binding. A context variable, not a
    principal field: signed tokens and stored records carry `asdict(principal)`.
    """
    token = _REPLAYED_LOGIN.set(record.get("receipt_family"))
    try:
        yield restore_principal(record)
    finally:
        _REPLAYED_LOGIN.reset(token)


def replayed_login() -> str | None:
    """The login family of the save that this context replays, or None outside a replay."""
    return _REPLAYED_LOGIN.get()


@contextmanager
def background_call(principal: Any, descriptor: Any) -> Iterator[None]:
    """Bind what a command needs when a background thread calls it for a stored principal.

    The write intake's replay and the import filer both run a command as the owner who asked for it,
    long after that request ended; they share this binding so that neither drifts from the other.
    """
    from . import capabilities, writer_lease
    from .governance import principal as principal_module

    token = _BACKGROUND.set(True)
    try:
        with (
            principal_module.request_scope(principal),
            capabilities.active_surface(descriptor) if descriptor is not None else _nothing(),
            principal_module.invocation_scope(),
            writer_lease.caller_holds_no_request_worker(),
        ):
            yield
    finally:
        _BACKGROUND.reset(token)


def invoke_in_background(principal: Any, descriptor: Any, command: Any, /, *args: Any, **kwargs: Any) -> Any:
    """Run one command for a stored principal from a background thread, bound as `background_call` binds it."""
    from . import writer_lease

    with background_call(principal, descriptor):
        return writer_lease.invoke_command(command, *args, **kwargs)


class _HeadWait:
    """How long retryable refusals have held each save in this run, on the monotonic clock.

    The monotonic clock stops while the machine sleeps, and a restart builds a new drainer, so neither
    a sleep nor downtime counts. Logins take turns, so several held saves alternate: each keeps its own
    entry, and a save of another login claimed between two attempts never restarts this save's wait.
    """

    def __init__(self) -> None:
        #: (first sighting, last sighting) of each held save's attempt generation.
        self._held: dict[tuple[str, int], tuple[float, float]] = {}

    def held_for(self, claim: _Claim) -> float:
        """Seconds since this run first saw this attempt generation of the save held; 0 the first time."""
        key, now = (claim.id, claim.generation), time.monotonic()
        # An entry not seen for longer than a head wait and the longest backoff left by another route. Age
        # from the first sighting would also drop a save still being retried whose attempts are far apart,
        # and restart its wait, so it would never give up.
        stale = now - 2 * head_wait_seconds() - MAX_BACKOFF_SECONDS
        for old in [old for old, (_, seen) in self._held.items() if seen < stale]:
            del self._held[old]
        since = self._held.get(key, (now, now))[0]
        self._held[key] = (since, now)
        return now - since

    def follow(self, claim: _Claim, generation: int) -> None:
        """Keep the wait running when the save's own partial retry moves it to `generation`.

        A resend that queues a gave-up save at the tail also takes a new generation, and there the wait starts again.
        """
        sighted = self._held.pop((claim.id, claim.generation), None)
        if sighted is not None:
            self._held[(claim.id, generation)] = sighted

    def forget(self, claim: _Claim) -> None:
        """The save left the drainer applied or failed."""
        self._held.pop((claim.id, claim.generation), None)


def _requeue(
    vault_root: Path, claim: _Claim, code: str, *, head_wait: _HeadWait | None = None, proved_no_effect: bool = False,
) -> bool:
    """Queue the claim again after a retryable refusal; False, leaving it applying, once the head wait has passed.

    Only the drainer passes `head_wait`; a direct replay without one never gives up.
    """
    if head_wait is not None and head_wait.held_for(claim) >= head_wait_seconds():
        return False
    delay = min(MAX_BACKOFF_SECONDS, FIRST_BACKOFF_SECONDS * 2 ** max(0, claim.attempts - 1))
    now = time.time()
    with _write(vault_root) as conn:
        conn.execute(
            "UPDATE intake SET state = ?, owner = NULL, updated_at = ?, next_attempt_at = ?, error_code = ?, "
            "commit_reached = CASE WHEN ? THEN 1 WHEN ? THEN 0 ELSE commit_reached END "
            "WHERE id = ? AND state = ? AND generation = ?",
            (QUEUED, now, now + delay, code, code in UNCERTAIN_REFUSALS, proved_no_effect,
             claim.id, APPLYING, claim.generation),
        )
    return True


def _finish_gave_up(vault_root: Path, claim: _Claim, code: str, *, proved_no_effect: bool = False) -> None:
    """Record a give-up from the commit marker as the attempt left it; the attempt can set it after the claim."""
    if code in UNCERTAIN_REFUSALS or (not proved_no_effect and _commit_marked(vault_root, claim)):
        unknown = _unproved_replay_effect()
        failure = unknown.code, unknown.as_public_dict()
        if claim.progress is not None:
            failure = _failed_with_progress(claim, *failure, proved=False)
        _finish_failed(vault_root, claim, *failure)
        return
    if claim.progress is not None:
        # The retry wrote nothing, so the earlier replay's reply is still each file's outcome.
        _give_up_source_rest(vault_root, claim, claim.progress, _busy_source_files(claim, claim.progress), code)
        return
    # With no effect, the retry binding stays open until the owner dismisses the save, so the text holds after any wait.
    _finish_failed(vault_root, claim, code, _gave_up(code, claimed=claim.replay_key is not None), keep_binding=True,
                   effect_proved=proved_no_effect)


def _gave_up(code: str, *, claimed: bool) -> dict[str, Any]:
    """The failure of a save with no effect that retryable refusals held at the head of the queue past the head wait.

    `claimed`: the save has a claim that its replay did not get to ask, so an earlier send may have landed.
    """
    held = "could not verify the login that sent this save" if code == LOGIN_UNREADABLE else "retried this save"
    return {
        "code": code,
        "message": f"the service {held} for {_head_wait_text()} and gave up so the saves waiting for it can run"
                   + (f"; {_EARLIER_SEND_UNKNOWN}" if claimed else ""),
        "remediation": ("Read the target once the service is available. If the save is not there, send the same save again. "
                        "It queues again under this reference." if claimed else
                        "Send the same save again once the service is available. It queues again under this reference."),
        "committed": None if claimed else False,
    }


def _head_wait_text() -> str:
    wait = head_wait_seconds()
    return f"{round(wait / 60)} minute(s)" if wait >= 120 else f"{round(wait)} second(s)"


def _give_up_source_rest(
    vault_root: Path, claim: _Claim, result: Mapping[str, Any], busy: Sequence[int], cause: str,
) -> None:
    """Fail a partly stored batch at the end of its head wait, naming each file.

    The row keeps the reply as its progress and its retry binding until it is dismissed, so a matching resend
    queues the batch again and replays only the files that no attempt stored.
    """
    progress = _source_progress(result, busy, _RETRYING_FILE_REASON)
    _finish_failed(vault_root, claim, *_gave_up_source_rest(result, busy, cause), keep_binding=True,
                   effect_proved=True, progress=progress)


def _gave_up_source_rest(result: Mapping[str, Any], busy: Sequence[int], cause: str) -> tuple[str, dict[str, Any]]:
    """The failure of a partly stored batch whose busy files the boundary still refused at the end of the head wait."""
    return _incomplete_batch(
        cause, _source_progress(result, busy, _GAVE_UP_FILE_REASON),
        f"it retried the rest for {_head_wait_text()} and gave up so the saves waiting for it can run",
        "Send the same save again to retry the files that failed on this receipt, "
        "or dismiss this receipt to free the copies it keeps.",
    )


def _failed_with_progress(
    claim: _Claim, code: str, refusal: Mapping[str, Any], *, proved: bool,
) -> tuple[str, dict[str, Any]]:
    """A later pass's failure of a partly stored batch, naming each file, with the pass's own code as its cause.

    The files that earlier passes stored stay named. The rest were not stored when this pass `proved` that it
    wrote nothing; otherwise every file this pass sent again has an unconfirmed outcome.
    """
    earlier = claim.progress or {}
    if proved:
        return _incomplete_batch(
            code, _source_progress(earlier, _busy_source_files(claim, earlier), _UNSTORED_FILE_REASON),
            f"the rest failed: {refusal.get('message')}",
            (f"{refusal.get('remediation') or ''} Name only the files that failed when you send them "
             "again, and dismiss this receipt to free the copies it keeps.").strip(),
        )
    from .write_intake_inputs import retried_positions

    # The pass retried every kept file that no earlier pass stored, not only the ones the boundary refused.
    retried = retried_positions(claim.inputs, earlier) if claim.inputs is not None else []
    return _incomplete_batch(
        code, _source_progress(earlier, retried, _UNCONFIRMED_FILE_REASON, write_intake_access.UNKNOWN_EFFECT),
        "it could not confirm the rest", "Check the files that the service could not confirm before sending them again.",
        unconfirmed=retried,
    )


def _incomplete_batch(
    cause: str, progress: Mapping[str, Any], rest: str, remediation: str, *, unconfirmed: Sequence[int] = (),
) -> tuple[str, dict[str, Any]]:
    """The failure of a partly stored batch: `SAVE_INCOMPLETE` with each file's outcome, the files that no attempt
    stored in `unapplied`, the files the last pass may have stored in `unconfirmed`, and the code of the refusal
    that ended it in `cause`."""
    from .client_artifacts import unapplied_files
    from .mutation_terminal import unapplied_parts

    stored, total = _stored_files(progress) or (0, 0)
    failure = {key: value for key, value in progress.items() if key != "unapplied"}
    failure.update(code=INCOMPLETE_SAVE, cause=cause, message=f"the service stored {stored} of {total} files; {rest}",
                   remediation=remediation, committed=stored > 0)
    failed = unapplied_files(progress["files"])
    # An earlier pass's `unapplied` named the files the last pass sent again as not stored; that pass may have
    # stored them, so they move to `unconfirmed` and `unapplied` keeps only the files that no attempt stored.
    sent_again = set(unconfirmed)
    unstored = [index for index in (failed["positions"] if failed is not None else ()) if index not in sent_again]
    if (unapplied := unapplied_parts(unstored)) is not None:
        failure["unapplied"] = unapplied
    if (maybe := unapplied_parts(unconfirmed)) is not None:
        failure["unconfirmed"] = maybe
    return INCOMPLETE_SAVE, failure


def _bounded_outcome(result: Any, *, attached_source: bool = False) -> dict[str, Any]:
    if not isinstance(result, Mapping):
        return {"result": str(result)[:1024]}
    text = _report_json(dict(result))
    if len(text.encode("utf-8")) <= _OUTCOME_LIMIT_BYTES:
        return json.loads(text)
    if attached_source and isinstance(result.get("files"), list):
        from .write_intake_inputs import compact_source_outcome

        return compact_source_outcome(result)
    from .mutation_terminal import omitted_input, unapplied_projection

    # A large reply keeps its top-level scalars (the summary, state, title and ids) and the parts it did not apply.
    bounded = {
        key: value
        for key, value in result.items()
        if isinstance(value, (str, int, float, bool)) or value is None
    }
    if (unapplied := unapplied_projection(result.get("unapplied"))) is not None:
        bounded["unapplied"] = unapplied
    if omitted := omitted_input(result):
        bounded["input_omitted"] = omitted
    return bounded


def _finish_applied(vault_root: Path, claim: _Claim, result: Any) -> None:
    now = time.time()
    with _write(vault_root) as conn:
        # Like every other transition, only the claim that still holds the row may finish it.
        finished = conn.execute(
            "UPDATE intake SET state = ?, owner = NULL, arguments = NULL, outcome = ?, error_code = NULL, "
            "updated_at = ?, finished_at = ? WHERE id = ? AND state = ? AND generation = ?",
            (APPLIED, _report_json(_bounded_outcome(result, attached_source=claim.inputs is not None)),
             now, now, claim.id, APPLYING, claim.generation),
        ).rowcount
        if finished and claim.inputs is not None:
            from .write_intake_inputs import mark_inputs_committed

            mark_inputs_committed(conn, claim.id, claim.inputs, result)
    if not finished:
        log.warning("write intake dropped a stale finish of %s", claim.id)
        return
    expires_at = now + claim.origin_ttl if claim.origin_ttl is not None else None
    _note_finished(vault_root, claim.origin, claim.id, expires_at, state=APPLIED)
    log.info("write intake applied %s", claim.id)


def _prune_applied(vault_root: Path) -> None:
    """After settlement, remove one indexed expiry batch without delaying its commit."""
    cutoff = time.time() - APPLIED_RETENTION_SECONDS
    aged = "FROM intake_scoped_receipts WHERE state = 'applied' AND finished_at < ?"
    now = time.monotonic()
    lock_deadline = now + _SCOPE_INDEX_LOCK_SECONDS
    try:
        with _store(vault_root, mode="read", deadline=lock_deadline) as conn:
            if not write_intake_access.indexed(conn) or conn.execute(f"SELECT 1 {aged} LIMIT 1", (cutoff,)).fetchone() is None:
                return
        with _write(vault_root, deadline=lock_deadline, work_deadline=lock_deadline + _SCOPE_BATCH_SECONDS) as conn:
            conn.execute(
                f"DELETE FROM intake WHERE seq IN (SELECT seq {aged} ORDER BY finished_at, seq LIMIT ?)",
                (cutoff, _APPLIED_PRUNE_ROWS),
            )
    except Exception:  # noqa: BLE001 - cleanup cannot undo the committed settlement
        log.debug("write intake could not prune an expired batch", exc_info=True)


def _finish_failed(
    vault_root: Path, claim: _Claim, code: str, refusal: Mapping[str, Any], rolled_back: bool = False,
    confirmed_cleanup: bool = False, keep_binding: bool = False, *, effect_proved: bool = False,
    progress: Mapping[str, Any] | None = None,
) -> None:
    """Fail the claim. `rolled_back` and `effect_proved` each say the refusal states the whole effect.

    `progress` replaces a partly stored batch's progress, which a resend that queues the batch again starts from.
    """
    now = time.time()
    stored_code = write_intake_access.CONFIRMED_CLEANUP if confirmed_cleanup else code
    # A partly stored batch whose last pass has an unknown effect keeps it unresolved, as `UNKNOWN_EFFECT` does.
    unknown = code == INCOMPLETE_SAVE and refusal.get("cause") == write_intake_access.UNKNOWN_EFFECT
    from . import write_intake_kept, write_intake_unknown

    # OpenSpec settle-unknown-save-outcomes, decision 5: a target match cannot settle a claim that still writes.
    unresolved = not confirmed_cleanup and (code == write_intake_access.UNKNOWN_EFFECT or unknown or (
        not (rolled_back or effect_proved) and _commit_marked(vault_root, claim)))
    from .mutation_terminal import whole_landing

    if (unresolved and progress is None and claim.inputs is None
            and write_intake_unknown.can_infer_replay_effect(vault_root, claim, seconds=_RECEIPT_SNAPSHOT_SECONDS)):
        custody, files = write_intake_kept.save_requirements(command_named(claim.command), claim.arguments)
        if (whole_landing(custody, committed=True, files=files)
                and write_intake_unknown.target_matches(vault_root, claim.command, claim.arguments, claim.principal)):
            _finish_applied(vault_root, claim, {"inferred": True, "committed": True})
            return
    # Read before the intake's write lock: the key may read a Records collection. A Source with attached files keeps
    # its own next step, so it takes no key. A failure that proves nothing committed keeps the key it gets, and so
    # does one whose effect is unknown, which a later save of its target makes read-first (decision 3).
    # A save refused because its name moved takes none either: the key would be the page that has the name now.
    target = None if claim.inputs is not None or code == write_intake_bound_target.MOVED_CODE else (
        write_intake_kept.failure_target(vault_root, claim.command, claim.arguments, claim.principal))
    # Classified while the call is in memory; the write below stores it only where the row ends unresolved.
    read_first = write_intake_kept.read_first_of(claim.command, claim.arguments)
    with _write(vault_root) as conn:
        # `keep_binding` marks a give-up whose receipt states its effect: see `write_intake_access.queues_again_sql`.
        finished = conn.execute(
            "UPDATE intake SET state = ?, owner = NULL, error_code = ?, error = ?, updated_at = ?, "
            "commit_reached = CASE WHEN ? THEN 0 WHEN ? THEN 1 ELSE commit_reached END, outcome = COALESCE(?, outcome), "
            "origin_ttl = CASE WHEN ? AND origin IS NOT NULL THEN 1e999 ELSE origin_ttl END, "
            "finished_at = ? WHERE id = ? AND state = ? AND generation = ? "
            f"RETURNING {write_intake_access.retry_deadline_sql()}",
            (FAILED, stored_code, _report_json(dict(refusal)), now, rolled_back or effect_proved, unknown,
             None if progress is None else _report_json(dict(progress)), keep_binding, now, claim.id, APPLYING,
             claim.generation),
        ).fetchone()
        if finished is not None and unresolved:
            write_intake_kept.classify_unresolved(conn, claim.id, claim.generation, read_first, now)
            write_intake_unknown.install_claim_index(conn)  # its claims may still settle it (decision 5)
        if finished is not None and target is not None:
            write_intake_kept.record_failure_target(conn, claim.id, claim.generation, target)
    if finished is None:
        log.warning("write intake dropped a stale finish of %s", claim.id)
        return
    _note_finished(vault_root, claim.origin, claim.id, finished[0], state=FAILED)
    _note_failed(vault_root)
    log.warning("write intake save %s failed with %s", claim.id, code)
    if not confirmed_cleanup:
        # The same call sent again and applied clears this failure from the notice, an unknown one included. The row
        # records its digest just after it publishes the failure; a call that lands in that gap leaves the row to
        # its owner.
        write_intake_kept.record_failed_call(vault_root, claim.command, claim.arguments, claim.id)
    if claim.replay_key is not None:
        # The row answers now. A refusal left under the caller's own key would refuse the call for good.
        from .writer_lease import get_manager

        get_manager().idempotency.drop_refusal(claim.replay_key, _refusal_scope(vault_root), claim.id)


# --------------------------------------------------------------------------- acceptance


@dataclass(frozen=True)
class _RetainedClaim:
    id: str
    state: str
    checked_at: float


class _RetainedAttachmentClaim(Exception):
    """Roll back provisional attachment aliases before answering a retained claim."""

    def __init__(self, claim: _RetainedClaim) -> None:
        super().__init__()
        self.claim = claim


def _retained_claim(conn: sqlite3.Connection, sequence: int, checked_at: float) -> _RetainedClaim:
    row = conn.execute("SELECT id, state FROM intake WHERE seq = ?", (sequence,)).fetchone()
    if row is None:
        raise _scoped_retry_unavailable()
    return _RetainedClaim(row["id"], row["state"], checked_at)


def _requeue_at_tail(conn: sqlite3.Connection, intake_id: str, origin: str | None, origin_ttl: float,
                     now: float) -> bool:
    """Queue a gave-up save with no effect again at the tail of the queue; False once it no longer qualifies.

    At its old place it would become the head again and hold every save that waits for it for another head wait.
    `seq` is both the queue order and the key of the side tables, whose triggers follow the move. The resend's
    own retry window replaces the binding the give-up kept open, so a later settlement follows the normal window.
    """
    row = conn.execute(
        f"SELECT seq FROM intake WHERE id = ? AND origin = ? AND {write_intake_access.queues_again_sql()}",
        (intake_id, origin),
    ).fetchone()
    if row is None:
        return False
    old = row[0]
    # AUTOINCREMENT order: above every seq ever assigned, as a new acceptance would get.
    new = conn.execute("SELECT MAX(COALESCE((SELECT seq FROM sqlite_sequence WHERE name = 'intake'), 0), "
                       "(SELECT COALESCE(MAX(seq), 0) FROM intake)) + 1").fetchone()[0]
    _follow_sequence_moves(conn)
    # A fresh replay identity, as for any attempt that never reached its commit.
    conn.execute(
        "UPDATE intake SET seq = ?, state = ?, owner = NULL, error = NULL, finished_at = NULL, named_at = NULL, "
        "origin_ttl = ?, attempts = 0, generation = generation + 1, updated_at = ?, next_attempt_at = ? WHERE seq = ?",
        (new, QUEUED, origin_ttl, now, now, old),
    )
    conn.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'intake'", (new,))
    from . import write_intake_kept

    # A failure that a later save answered is open again: its mark no longer describes it.
    write_intake_kept.forget_later_save(conn, new)
    return True


@dataclass(frozen=True)
class _QueueAgain:
    """A resend matched a gave-up save with no effect; it queues again once the caller's access holds."""

    id: str


#: Open receipts whose store request still runs in this process: the receipt holds the head of the queue, so the
#: drainer never replays a save that its own request is about to settle.
_RUNNING_RECEIPTS: set[str] = set()
_RUNNING_RECEIPTS_LOCK = threading.Lock()
#: Writes the open receipt of the call on this thread, for the store's queue to call before it marks a request abandoned.
_OPEN_RECEIPT: contextvars.ContextVar[Callable[[], OpenReceipt | None] | None] = contextvars.ContextVar(
    "exomem_open_receipt", default=None)


def _receipt_request_runs(intake_id: str) -> bool:
    with _RUNNING_RECEIPTS_LOCK:
        return intake_id in _RUNNING_RECEIPTS


def receipt_before_abandon() -> OpenReceipt | None:
    """Write the open receipt of an uncertain save, before its store request is marked abandoned. None: no receipt."""
    write = _OPEN_RECEIPT.get()
    return None if write is None else write()


@dataclass(eq=False)
class OpenReceipt:
    """The open receipt of a save whose store request outlived its caller's wait, settled by that request.

    One settler per receipt: the request settles it while it runs here, and the drainer waits meanwhile. Each
    settlement is a conditional update on the row's state and generation, so the first one wins.
    """

    id: str
    vault_root: Path
    origin: str
    origin_ttl: float
    custody: Any
    files: int
    #: What the receipt answers if the save lands and its reply is lost.
    without_reply: Mapping[str, Any]
    generation: int = 0

    def settle(self, result: Any, error: BaseException | None, *, answered: bool) -> None:
        """Apply the end of the request to the receipt. `answered`: the caller has not left, and answers with it.

        A proven whole landing ends the receipt as applied. A refusal that proves nothing committed,
        raised as an `OpError` or as a "CODE: reason" error, ends it only when the caller answers with that refusal
        (the kept input then stands for the save); after the caller left, the drainer's replay under the same
        identity runs the save. Any other end, and a commit that left parts unapplied, leaves the row open with its
        commit unconfirmed, so the replay settles through the save's claim, names what it left out, and never
        writes twice.
        """
        from . import write_intake_kept
        from .mutation_terminal import whole_landing
        from .writer_lease import late_reply

        if error is None:
            # A worker save's leaf result is the worker's to project, and this caller has left it.
            result = late_reply(result)
            if result is None:
                # No reply to store: the replay settles the save through its claim and never writes it twice.
                return self._mark_commit_unconfirmed()
        verdict = None if error is None else write_intake_kept.commit_answer(error)
        if error is None and whole_landing(self.custody, result, committed=True, full_reply=True, files=self.files):
            self._settle_applied(result)
        elif verdict is True and whole_landing(self.custody, committed=True, files=self.files):
            self._settle_applied(self.without_reply)
        elif verdict is False:
            if answered:
                self._withdraw()
        else:
            self._mark_commit_unconfirmed()

    def _settle_applied(self, result: Any) -> None:
        now = time.time()
        try:
            with _write(self.vault_root) as conn:
                settled = conn.execute(
                    "UPDATE intake SET state = ?, owner = NULL, arguments = NULL, outcome = ?, error_code = NULL, "
                    "updated_at = ?, finished_at = ? WHERE id = ? AND state = ? AND generation = ?",
                    (APPLIED, _report_json(_bounded_outcome(result)), now, now, self.id, QUEUED, self.generation),
                ).rowcount
        except Exception:  # noqa: BLE001 - the drainer's replay reads the commit from the claim and settles it
            log.warning("write intake could not settle receipt %s as applied", self.id, exc_info=True)
            return
        if settled:
            _note_finished(self.vault_root, self.origin, self.id, now + self.origin_ttl, state=APPLIED)

    def _withdraw(self) -> None:
        try:
            with _write(self.vault_root) as conn:
                _add_retry_indexes(conn)
                conn.execute("DELETE FROM intake WHERE id = ? AND state = ? AND generation = ?",
                             (self.id, QUEUED, self.generation))
        except Exception:  # noqa: BLE001 - a row left behind is replayed by the drainer, which reads the claim
            log.warning("write intake could not withdraw receipt %s", self.id, exc_info=True)
            return
        _note_finished(self.vault_root, self.origin, self.id, None, state=FAILED)

    def _mark_commit_unconfirmed(self) -> None:
        try:
            with _write(self.vault_root) as conn:
                conn.execute("UPDATE intake SET commit_reached = 1 WHERE id = ? AND state = ? AND generation = ?",
                             (self.id, QUEUED, self.generation))
        except Exception:  # noqa: BLE001 - the drainer's replay reads the claim whatever this mark says
            log.warning("write intake could not mark receipt %s unconfirmed", self.id, exc_info=True)

    def release(self) -> None:
        """The request ended: the drainer may take the receipt's row."""
        with _RUNNING_RECEIPTS_LOCK:
            _RUNNING_RECEIPTS.discard(self.id)


@dataclass
class Admission:
    """One eligible save on its way through the dispatcher."""

    drainer: Drainer
    command: Any
    #: The arguments as JSON text, the form the drainer replays.
    encoded: str
    control: dict[str, Any]
    principal: dict[str, Any]
    surface: dict[str, Any] | None
    #: The dispatcher's own idempotency identity and its retry window; a save without one is not admitted.
    origin: str
    origin_ttl: float
    #: The refusal that the arguments alone are certain to get. A save that would queue raises it
    #: instead, because a queued receipt for it would only fail later, at the replay.
    refusal: Exception | None = None
    #: The same, for a refusal that needs a read of the vault's declarations. Only a save that is
    #: about to queue runs it (`certain_refusal`), so a save that never meets contention reads nothing.
    declared_refusal: Callable[[], Exception | None] | None = None
    #: The call's arguments, whose own references the terminal filter leaves as sent.
    arguments: Mapping[str, Any] = field(default_factory=dict)
    #: A verified authorization session can share the execution identity, but never receives custody or a receipt.
    claim_only: bool = False
    #: Whether the save may be accepted before its dispatch.
    early: bool = False
    #: Reads the claim that the dispatcher takes for this call (`writer_lease.claimed_origin`), which an open receipt
    #: settles through. It can wait for a collection's title, so only a call that needs the claim asks.
    claimed: Callable[[], ReplayOrigin | None] = lambda: None
    #: The save is never queued when the boundary is busy, only receipted when its outcome is unconfirmed.
    receipt_only: bool = False
    source_schema: Any = None
    source_mode: SourceIntakeMode = "off"
    #: The identity whose claim a queued row of this call runs through, once that claim stayed unread or unknown.
    through_claim: ReplayOrigin | None = field(default=None, init=False)
    #: The page that each page field named when the call started, for a replay that runs after the name moved on.
    page_keys: dict[str, str | None] = field(default_factory=dict, init=False)
    page_lookup: write_intake_bound_target.PageLookup | None = field(default=None, init=False, repr=False)
    _released: bool = field(default=False, init=False, repr=False)

    @property
    def receipt_scopes(self) -> tuple[str, ...]:
        return write_intake_access.scopes(self.principal)

    def _check_receipt_access(self, *, before_read: bool = False) -> None:
        from .governance.principal import effective_principal

        # After the read, the stored answer already belongs to this login, so a retryable refusal reveals nothing.
        _check_login(effective_principal(), write=True, record_delivery=not before_read)

    def run(self, call: Callable[[], Any]) -> Any:
        """Run or queue the save, beside the lookup of the pages it names."""
        if self.drainer.running and not self.claim_only and enabled():
            # Before any wait: a page renamed while the save waits is still the page that its caller named.
            self.page_lookup = write_intake_bound_target.PageLookup(
                self.drainer.vault_root, self.command, self.arguments)
        try:
            return self._run(call)
        finally:
            if self.page_lookup is not None:
                self.page_lookup.abandon()

    def _take_page_keys(self) -> None:
        """Before an insert opens: the wait for the lookup must hold up no other save."""
        if self.page_lookup is not None:
            self.page_keys = self.page_lookup.keys()

    def _keep_page_keys(self, conn: sqlite3.Connection, intake_id: str) -> None:
        write_intake_bound_target.keep(
            conn, intake_id, self.page_keys, self.page_lookup.sent_at if self.page_lookup is not None else None)

    def _run(self, call: Callable[[], Any]) -> Any:
        """Run the save, or queue it when the boundary stays busy.

        A fresh save skips the intake store while the in-memory claim index has coverage.
        If the index lacks coverage, the durable lookup has to establish that dispatch is safe.
        """
        started = time.monotonic()
        # One expiry instant covers both the identity probe and its authorized read.
        checked_at = time.time()
        wait = intake_wait_seconds()
        deadline = started + wait
        retry_deadline = started + (wait or _STORE_TIMEOUT_SECONDS)
        retry_work_deadline = started + _STORE_TIMEOUT_SECONDS
        in_flight = False
        after_wait = None
        rewound = False
        try:
            known = self._enter_origin()
            checked_at = min(checked_at, time.time())
            in_flight = known is None
        except OpError:
            raise
        except Exception as error:  # noqa: BLE001 - no execution without a reliable admission check
            log.warning("write intake could not check a resend of a %s save", self.command.name, exc_info=True)
            raise _scoped_retry_unavailable() from error
        if known is not None:
            initially_open = known[0] if known[1] in _OPEN_STATES else None
            # Before the legacy index exists, startup only cached applied terminals.
            self.drainer.prepare_retained_origins(retry_deadline, work_deadline=retry_work_deadline)
            known = self.drainer.retained_origin(self.origin) or known
            answer = self._known_answer(*known, checked_at=checked_at, observed_open=initially_open)
            if answer is not None:
                return answer
            # A disappeared receipt can admit a new save. Recheck after acquiring exclusive admission.
            after_wait = self._enter_origin(hold_known=True)
            # A replacement may have settled under a rewind while this send was out of admission.
            resumed_at = time.time()
            rewound = resumed_at < checked_at
            checked_at = min(checked_at, resumed_at)
            in_flight = True
        try:
            # A known receipt must still answer if the legacy database is temporarily unavailable.
            self.drainer.prepare_retained_origins(retry_deadline, work_deadline=retry_work_deadline)
            retained = self.drainer.retained_origin(self.origin) or after_wait
            held_open = after_wait[0] if after_wait is not None and after_wait[1] in _OPEN_STATES else None
            if retained is not None and (retained != known or held_open is not None or rewound):
                answer = self._known_answer(*retained, checked_at=checked_at, observed_open=held_open)
                if answer is not None:
                    return answer
            elif retained is None and self.drainer.retry_index_may_miss(checked_at):
                durable = self._durable_claim(checked_at)
                if durable is not None:
                    answer = self._known_answer(*durable, checked_at=checked_at)
                    if answer is not None:
                        return answer
            if not enabled():
                return self._run_checked(call, deadline)
            if self.early:
                from .writer_lease import ClaimState

                claim = self._own_claim(deadline)
                if claim is None or (
                    claim is ClaimState.UNKNOWN and self.drainer.running and self._queue_waits()
                ):
                    self._run_through_claim()
                elif claim is not ClaimState.FREE:
                    note_resend()
                    try:
                        if claim is ClaimState.OPEN and self.drainer.running and self._queue_waits():
                            _refuse_open_claim()
                        return self._answer_from_claim(claim, call, deadline)
                    except OpError as error:
                        if error.code != "MUTATION_ACKNOWLEDGEMENT_PENDING" or not self.drainer.running:
                            raise
                        # The identical claim may still commit: the receipt settles through it, never a second write.
                        try:
                            return self._accept(reason=error.code, started=started, settles_through=self.claimed())
                        except _IntakeCapacityRefusal:
                            raise error from None
                if not self.drainer.running:
                    raise _scoped_retry_unavailable()
                # A refusal now would deny a save that its claim may hold; the replay refuses it if it does not.
                if self.through_claim is None and (refusal := self.certain_refusal()) is not None:
                    raise refusal
                if self.source_schema is not None:
                    return self._accept_source(call)
                try:
                    return self._accept(reason="before_dispatch", started=started)
                except (_ReceiptUnavailable, _ScopedRetryUnavailable, _IntakeCapacityRefusal, _HeldDuringAdmission):
                    raise
                except Exception as error:  # noqa: BLE001 - an unavailable intake must not fall through to execution
                    log.warning("write intake could not accept a %s save before dispatch", self.command.name, exc_info=True)
                    raise _scoped_retry_unavailable() from error
            return self._run_in_flight(call, started, deadline)
        except _HeldDuringAdmission as held:
            from .governance.principal import effective_principal

            _release_admission(effective_principal())
            raise held.refusal from None
        except _IntakeCapacityRefusal as full:
            if self.through_claim is None:
                raise
            raise _undenied(full) from None
        finally:
            if in_flight:
                self.drainer.end_accept(self.origin)

    def _enter_origin(self, *, hold_known: bool = False) -> tuple[str, str] | None:
        try:
            return self.drainer.enter(
                self.origin, hold_known=hold_known, require_running=self.early,
            )
        except TimeoutError as error:
            if self.early:
                raise _scoped_retry_unavailable() from error
            raise OpError(
                "MUTATION_BUSY", "the same save is still being sent",
                "Send it again in a moment with the same idempotency key.",
                details={"status": "retryable", "committed": None},
            ) from error

    def certain_refusal(self) -> Exception | None:
        """The refusal this save is certain to get, read once and only for a save about to queue.

        It is raised in place of the call, outside `invoke_command`'s terminal filter, so it leaves through
        that filter here, as the same refusal from the call does. An argument refusal quotes only the
        caller's own arguments, or, for a capture that names no kind, the kinds this caller may see, so a
        filter fault still raises it, as before the declared check existed. A
        declared refusal quotes the vault's own declaration, so one that the filter cannot release is
        dropped: the save goes on as if none were known, and its own refusal comes from the call or the
        replay.
        """
        if self.refusal is not None:
            if not self._released:
                self._released = True
                self._filter(self.refusal)
            return self.refusal
        if self.declared_refusal is not None:
            read, self.declared_refusal = self.declared_refusal, None
            try:
                declared = read()
            # `ReadBudgetExhausted` is a `BaseException` on purpose: `Exception` alone lets a spent budget lose the save.
            except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - a declaration that cannot be read leaves the save queueable
                log.debug("write intake could not read the declarations of a %s save", self.command.name,
                          exc_info=True)
                declared = None
            if declared is not None and self._filter(declared):
                self._released = True
                self.refusal = declared
        return self.refusal

    def _filter(self, refusal: Exception) -> bool:
        """Pass `refusal` through the terminal egress filter in place; False when the filter faults."""
        from .governance import egress

        try:
            egress.postfilter_error(
                self.command.name, refusal, self.drainer.vault_root, request_kwargs=self.arguments
            )
        except Exception:  # noqa: BLE001 - the caller decides what an unfiltered refusal does
            log.warning("write intake could not filter the refusal of a %s save", self.command.name,
                        exc_info=True)
            return False
        return True

    def _run_in_flight(self, call: Callable[[], Any], started: float, deadline: float) -> Any:
        from .writer_lease import ClaimState

        if self.claim_only or not self.drainer.running:
            return self._run_checked(call, deadline)
        receipted = partial(self._with_open_receipt, call, started)
        if self.receipt_only:
            # Busy keeps its own refusal and wait; only an unconfirmed outcome gets the receipt that names it.
            return self._run_checked(receipted, deadline)
        if save_answer.active():
            # An interactive covered save under the answer budget never queues: it runs, or answers busy with its
            # input kept (`save_answer`). Beside another save in flight it would wait for the
            # boundary, so a refusal that its arguments or the served snapshot already prove comes
            # first.
            if save_answer.others_in_flight() and self.certain_refusal() is not None:
                raise self.refusal
            return self._run_checked(receipted, deadline)
        if self._queue_waits():
            claim = self._own_claim(deadline)
            if claim is not ClaimState.FREE:
                return self._answer_in_turn(claim, receipted, "queue_not_empty", started, deadline)
            if self.certain_refusal() is not None:
                # Refused whether it runs after the queue or never: waiting would only delay the answer.
                raise self.refusal
            # A queue rarely empties within a caller's wait, so waiting for it only delays the receipt.
            try:
                # Behind earlier queued saves: run after them, never before.
                return self._accept(reason="queue_not_empty", started=started)
            except (_ReceiptUnavailable, _ScopedRetryUnavailable, _IntakeCapacityRefusal, _HeldDuringAdmission):
                raise
            except Exception:  # noqa: BLE001 - an intake that cannot write runs the save now
                log.warning("write intake could not queue a %s save behind its queue", self.command.name,
                            exc_info=True)
        token = _WAIT_CAP.set((started, deadline))
        queueable = _QUEUEABLE.set(self.refusal is None)
        try:
            return receipted()
        except OpError as error:
            if not _refused_unrun(error):
                raise
            claim = self._own_claim(deadline)
            # The refusal's cause when it names one (a spent call budget, a moved auxiliary), so
            # the queued row says why it waited and the cause can be counted.
            reason = str(error.details.get("cause") or error.code)
            if claim is ClaimState.FREE:
                if self.certain_refusal() is not None:
                    raise self.refusal from error
                try:
                    return self._accept(reason=reason, started=started)
                except (_ReceiptUnavailable, _ScopedRetryUnavailable, _IntakeCapacityRefusal, _HeldDuringAdmission):
                    raise
                except Exception:  # noqa: BLE001 - an intake that cannot write leaves today's refusal
                    log.warning("write intake could not accept a %s save", self.command.name, exc_info=True)
                    raise error from None
        finally:
            _QUEUEABLE.reset(queueable)
            _WAIT_CAP.reset(token)
        return self._answer_in_turn(claim, receipted, reason, started, deadline)

    def _queue_waits(self) -> bool:
        try:
            return self.drainer.has_backlog()
        except Exception:  # noqa: BLE001 - an intake fault must not stop an ordinary save
            log.warning("write intake could not read its queue", exc_info=True)
            return False

    def _own_claim(self, until: float) -> ClaimState | None:
        """What the claim of this call's own key says, or None while it stays unread.

        One read has a bound that a loaded process can miss, so a miss is read again until `until`, and for a moment
        even after that. An answer budget ends the repeats with its own wait, which is spent by a refusal, and that moment.
        """
        from .collection_refs import CreateRunning, TitleAmbiguity
        from .writer_lease import ClaimState, get_manager

        answer_by = save_answer.wait_deadline()
        until = max(until if answer_by is None else min(until, answer_by), time.monotonic() + _CLAIM_ANSWER_SECONDS)
        while True:
            try:
                claimed = self.claimed()
                return ClaimState.FREE if claimed is None else get_manager().idempotency.claim_state(claimed)
            except TitleAmbiguity:
                raise  # the call names no one collection, so it cannot run either
            except CreateRunning:
                # The collection is being made, so it holds no row of an earlier send. One that an earlier send saved into a
                # collection of this title went with that collection, or stands where it was renamed to.
                return ClaimState.FREE
            except (OSError, sqlite3.Error, OpError, RuntimeError, request_budget.ReadBudgetExhausted) as error:
                if isinstance(error, request_budget.ReadBudgetExhausted) or time.monotonic() >= until:
                    log.warning("write intake could not read the claim of a %s save", self.command.name, exc_info=True)
                    return None
            time.sleep(_CLAIM_READ_PAUSE_SECONDS)

    def _answer_in_turn(
        self, claim: ClaimState | None, call: Callable[[], Any], reason: str, started: float, until: float
    ) -> Any:
        """Answer a call that cannot run now and has a claim, or may have one; it runs ahead of no save that waits."""
        from .writer_lease import ClaimState

        if claim is None or claim is ClaimState.UNKNOWN:
            self._run_through_claim()
            try:
                return self._accept(reason=reason, started=started)
            except (_ReceiptUnavailable, _ScopedRetryUnavailable, _IntakeCapacityRefusal, _HeldDuringAdmission):
                raise
            except Exception as error:  # noqa: BLE001 - run now, it could pass the saves that wait
                log.warning("write intake could not queue a %s save through its claim", self.command.name, exc_info=True)
                raise _claim_unread() from error
        if claim is ClaimState.OPEN and self._queue_waits():
            # Its own route may run the call again. A receipt settles it through that claim, in its turn.
            note_resend()
            return self._with_open_receipt(_refuse_open_claim, started)
        return self._answer_from_claim(claim, call, until)

    def _run_through_claim(self) -> None:
        """Have the queue run this call through the claim of its own key, instead of under its receipt's key.

        The claim is unread or its outcome is unknown. In its turn the save runs once, or is answered from the claim
        where that proves that it landed. Under its receipt's key a landed save would be saved again.
        """
        from .collection_refs import TitleAmbiguity

        note_resend()
        try:
            self.through_claim = self.claimed()
        except TitleAmbiguity:
            raise
        except (OSError, sqlite3.Error, OpError, RuntimeError) as error:
            raise _claim_unread() from error

    def _answer_from_claim(self, claim: ClaimState, call: Callable[[], Any], until: float) -> Any:
        """Answer a call whose key has a claim; never queue it as a new save.

        The call's own route answers from the claim. A settled claim can answer by itself, so the route gets only a
        moment for the fuller answer; any other claim gets the route's ordinary wait.
        """
        from .writer_lease import ClaimState

        note_resend()
        if claim is ClaimState.OPEN or claim is ClaimState.UNKNOWN:
            return self._run_checked(call, until, claimed=True)
        now = time.monotonic()
        token = _WAIT_CAP.set((now, now + _CLAIM_ANSWER_SECONDS))
        try:
            return self._run_checked(call, until, claimed=True)
        finally:
            _WAIT_CAP.reset(token)

    def _run_checked(self, call: Callable[[], Any], until: float, *, claimed: bool = False) -> Any:
        """Run the call; where a busy refusal ends it, the claim of its key says what became of the save.

        A full line or a busy store refuses a call before anything reads that claim, so the refusal speaks of this
        send alone. Told "not saved", the client's next send, or a redeem of the kept input, would save it twice.
        `claimed` says that the key had a claim before: gone by now, it proves nothing, because the claim of a landed
        save also goes when its window ends.
        """
        from .write_intake_kept import already_landed_answer
        from .writer_lease import ClaimState, committed_claim_refusal, key_reused_refusal

        try:
            return call()
        except OpError as error:
            if not _refused_unrun(error) and not (claimed and error.code in ACCEPTED_REFUSALS):
                raise
            claim = self._own_claim(until)
            if claim is ClaimState.SAVED:
                return already_landed_answer()
            if not _refused_unrun(error) or (claim is ClaimState.FREE and not claimed):
                raise  # it read the claim itself, or nothing was saved
            if claim is ClaimState.OTHER_INPUT:
                raise key_reused_refusal() from error
            if claim is ClaimState.COMMITTED:
                raise committed_claim_refusal() from error
            raise _claim_unread() from error

    def _with_open_receipt(self, call: Callable[[], Any], started: float) -> Any:
        """Run the save; an uncertain outcome answers "Not confirmed yet" with an open receipt that settles it.

        The collection store writes the receipt through `receipt_before_abandon`, before it marks its request
        abandoned. An uncertain outcome that no store request here caused (a resend of a claim that still executes,
        a commit whose acknowledgement could not be stored) gets its receipt once the refusal reaches this seam.
        """
        written: list[dict[str, Any]] = []
        token = _OPEN_RECEIPT.set(lambda: self._write_open_receipt(written, started))
        try:
            return call()
        except OpError as error:
            if error.code not in UNCERTAIN_REFUSALS:
                raise
            if not written and (saved := self._saved_without_reply(error)) is not None:
                return saved
            try:
                return written[0] if written else self._open_receipt_reply(started, error.code)[0]
            except _StatusUnavailable as unchecked:
                # The receipt is written, only the login could not be checked: the refusal names the receipt.
                raise (unchecked if hasattr(unchecked, "kept") else error) from None
            except (_ReceiptUnavailable, _ScopedRetryUnavailable, _IntakeCapacityRefusal):
                raise error from None
            except Exception:  # noqa: BLE001 - without a receipt the caller keeps the bare refusal
                log.warning("write intake could not write the open receipt of a %s save", self.command.name,
                            exc_info=True)
                raise error from None
        finally:
            _OPEN_RECEIPT.reset(token)

    def _saved_without_reply(self, error: OpError) -> dict[str, Any] | None:
        """The answer to a call whose claim says that it landed and that its reply was lost: nothing is open, so it
        gets no receipt. None for any other refusal, and for a save that can have left a part of its input out."""
        from .mutation_terminal import whole_landing
        from .write_intake_kept import already_landed_answer, save_requirements
        from .writer_lease import note_lost_reply, result_lost

        if not result_lost(error):
            return None
        custody, files = save_requirements(self.command, self.arguments)
        if not whole_landing(custody, None, committed=True, files=files, full_reply=False):
            return None
        note_lost_reply()
        return {**already_landed_answer(), **saved_without_reply(self.command, self.arguments)}

    def _write_open_receipt(self, written: list[dict[str, Any]], started: float) -> OpenReceipt | None:
        """Write the receipt for the store request of this call; None when none could be written or one already exists."""
        try:
            reply, receipt = self._open_receipt_reply(started, "MUTATION_ACKNOWLEDGEMENT_PENDING", hold=True)
        except Exception:  # noqa: BLE001 - the request is marked abandoned instead, and its input is kept if it fails
            log.warning("write intake could not write the open receipt of a %s save", self.command.name, exc_info=True)
            return None
        written[:] = [reply]
        return receipt

    def _open_receipt_reply(self, started: float, reason: str, *, hold: bool = False) -> tuple[dict[str, Any], OpenReceipt | None]:
        """The reply of an uncertain save, and its receipt when this call wrote one that its request settles."""
        reply = self._accept(reason=reason, started=started, settles_through=self.claimed(), hold_head=hold)
        intake_id = str(reply["queued_write"]["ref"]).removeprefix(REF_PREFIX)
        receipt = None
        if hold and _receipt_request_runs(intake_id):
            from .write_intake_kept import save_requirements

            custody, files = save_requirements(self.command, self.arguments)
            receipt = OpenReceipt(intake_id, self.drainer.vault_root, self.origin, self.origin_ttl, custody, files,
                                  saved_without_reply(self.command, self.arguments))
        title = _stored_title(self.arguments, self.command) or "this save"
        # This call returns an open receipt that can answer the caller's next request.
        reply = {**reply, "committed": None, "user_summary": (
            f"Not confirmed yet: Evermatter is still finishing {title} and will tell you the outcome on your next call."
        )}
        return reply, receipt

    def _known_answer(
        self, intake_id: str, state: str, *, checked_at: float, observed_open: str | None = None,
        during_admission: bool = False,
    ) -> dict[str, Any] | None:
        note_resend()
        if self.claim_only:
            # An authorization session reads no receipt: the earlier save's state answers (decision 4).
            answer = self._newest_answer(checked_at)
            if isinstance(answer, _Held):
                raise answer.refusal
            return answer
        if during_admission:
            from .governance.principal import effective_principal

            _check_admission_authority(effective_principal(), accepted=True)
        else:
            self._check_receipt_access(before_read=True)
        if observed_open is None and state in _OPEN_STATES:
            observed_open = intake_id
        try:
            answer = _with_store_retry(lambda: self._stored_answer(checked_at, observed_open))
        except (_ReceiptUnavailable, _ScopedRetryUnavailable):
            raise
        except Exception as error:  # noqa: BLE001 - a known save never runs again
            log.warning("write intake answered a resend from its index", exc_info=True)
            if not self.principal.get("administrative_ingress"):
                # The read failed, so whose save it is stays unchecked: the call is retryable, never missing.
                raise _scoped_retry_unavailable() from error
            return _index_answer(intake_id, state)
        if answer is not None and not during_admission:
            self._check_receipt_access()
        if isinstance(answer, _QueueAgain):
            return self._queue_again(answer.id)
        if isinstance(answer, _Held):
            if during_admission:
                raise _HeldDuringAdmission(answer.refusal)
            raise answer.refusal
        return answer

    def _durable_claim(self, checked_at: float) -> tuple[str, str] | None:
        """Check retry identity before borrowing capacity to read a receipt."""
        try:
            with _bounded_receipt_snapshot(self.drainer.vault_root) as conn:
                sequence = self._latest_retained_sequence(conn, checked_at)
                if sequence is None:
                    return None
                row = conn.execute("SELECT id, state FROM intake WHERE seq = ?", (sequence,)).fetchone()
                return row["id"], row["state"]
        except FileNotFoundError:
            # The private owner-path check proved that this vault has no intake database yet.
            return None
        except (OSError, sqlite3.Error, RuntimeError, OpError) as error:
            raise _scoped_retry_unavailable() from error

    def _latest_retained_sequence(self, conn: sqlite3.Connection, now: float) -> int | None:
        open_row = conn.execute(
            "SELECT seq FROM intake WHERE origin = ? AND state IN ('queued', 'applying')", (self.origin,),
        ).fetchone()
        # The first read pins the WAL snapshot. Later statements need no lock wait.
        conn.execute("PRAGMA busy_timeout=0")
        if open_row is not None:
            return open_row["seq"]
        return write_intake_access.latest_retained_retry_sequence(conn, self.origin, now)

    def _stored_answer(self, now: float, observed_open: str | None,
                       claims_read: bool = False) -> dict[str, Any] | _QueueAgain | _Held | None:
        # A missing database leaves the indexed receipt as the only available evidence.
        with _bounded_receipt_snapshot(self.drainer.vault_root) as conn:
            # A cached claim proves that executing again is unsafe. Its terminal can
            # be stale after a dismissal, another settlement or a wall-clock rollback.
            if observed_open is not None:
                anchor = conn.execute("SELECT seq FROM intake WHERE id = ? AND origin = ?",
                                      (observed_open, self.origin)).fetchone()
                conn.execute("PRAGMA busy_timeout=0")
            else:
                anchor = None
            sequence = anchor["seq"] if anchor is not None else self._latest_retained_sequence(conn, now)
            if sequence is None:
                return None
            row = conn.execute(f"SELECT {_retry_binding(conn)} FROM intake WHERE seq = ?", (sequence,)).fetchone()
            scopes = self.receipt_scopes
            exact = write_intake_access.row_matches(row, scopes)
            owned = exact or write_intake_access.row_matches(
                row, scopes, prior_login=lambda stored: write_intake_access.same_legacy_family(conn, self.principal, stored),
            )
            position = _position(conn, row["seq"], scopes) if exact and row["state"] in _OPEN_STATES else None
            payload = conn.execute("SELECT outcome, error FROM intake WHERE seq = ?", (row["seq"],)).fetchone() \
                if row["state"] in (APPLIED, FAILED) else None
        if not owned:
            # Another sign-in's save is the newest of the origin: its state answers, never its receipt (decision 4).
            answer = self._earlier_answer(row, payload, now, claims_read)
            # Where it lets the call run, the caller's own live receipt still answers: a legacy repeat can leave
            # another login's refused row above the caller's own landed save, which must not run twice.
            return answer if answer is not None else self._own_answer(now, claims_read)
        return self._owned_answer(row, payload, now, observed_open, claims_read, position=position)

    def _given_title(self) -> str | None:
        """The title the caller's own call gave, bounded, for the queued answer; never one read from the vault."""
        from . import write_intake_kept

        title = write_intake_kept.titled(self.arguments)
        return title.strip()[:_TITLE_CHARS] if title else None

    def _own_answer(self, now: float, claims_read: bool) -> dict[str, Any] | _QueueAgain | _Held | None:
        """The caller's own newest live receipt of the origin under its login or a verified older alias, if any."""
        with _bounded_receipt_snapshot(self.drainer.vault_root) as conn:
            sequence = write_intake_access.latest_scoped_retry_sequence(conn, self.principal, self.origin, now)
            row = None if sequence is None else conn.execute(
                f"SELECT {_retry_binding(conn)} FROM intake WHERE seq = ?", (sequence,)).fetchone()
            scopes = self.receipt_scopes
            if not write_intake_access.exact_lookup_matches(conn, row, self.principal, scopes):
                return None
            exact = write_intake_access.row_matches(row, scopes)
            position = _position(conn, row["seq"], scopes) if exact and row["state"] in _OPEN_STATES else None
            payload = conn.execute("SELECT outcome, error FROM intake WHERE seq = ?", (row["seq"],)).fetchone() \
                if row["state"] in (APPLIED, FAILED) else None
        return self._owned_answer(row, payload, now, None, claims_read, position=position)

    def _owned_answer(self, row: sqlite3.Row, payload: sqlite3.Row | None, now: float, observed_open: str | None,
                      claims_read: bool, *, position: int | None) -> dict[str, Any] | _QueueAgain | _Held | None:
        """Answer a call from a retained row of its own login."""
        if row["state"] in _OPEN_STATES:
            return _receipt(row, position=position, title=self._given_title())
        if row["finished_at"] is None or (
            row["id"] != observed_open and (row["retry_deadline"] or 0.0) <= now
        ):
            return None
        if row["state"] == APPLIED:
            # The original identity never committed; the queued replay did.
            outcome = _applied_result(payload) or {}
            return self._applied_answer(row["id"], outcome)
        if row["state"] == FAILED and row["unresolved_effect"]:
            return self._unknown_answer(row["id"], now, observed_open, claims_read, owned=True)
        if row["state"] == FAILED:
            if row["queues_again"]:
                return _QueueAgain(row["id"])
            return _failed_answer(row, payload["error"])
        return None

    def _landed_since_give_up(self, now: float) -> dict[str, Any] | None:
        from .write_intake_kept import already_landed_answer
        from .writer_lease import get_manager

        try:
            with _bounded_receipt_snapshot(self.drainer.vault_root) as conn:
                row = conn.execute(
                    f"SELECT {_retry_binding(conn)}, intake.outcome FROM intake WHERE origin = ? AND state = ? "
                    "ORDER BY seq DESC LIMIT 1", (self.origin, APPLIED),
                ).fetchone()
        except FileNotFoundError:
            row = None
        except (OSError, sqlite3.Error, RuntimeError, OpError) as error:
            raise _scoped_retry_unavailable() from error
        if row is not None and (row["retry_deadline"] or 0.0) > now:
            return self._landed_answer(row, row, details=True)
        try:
            claimed = self.claimed()
            completed = None if claimed is None else get_manager().idempotency.completed_claim(claimed)
        except (OSError, sqlite3.Error, OpError, RuntimeError, TimeoutError):
            raise _scoped_retry_unavailable() from None
        if completed is None:
            return None
        return already_landed_answer()

    def _newest_answer(self, now: float) -> dict[str, Any] | _Held | None:
        """The answer by state of the newest retained row of the origin, for a caller that reads no receipt."""
        try:
            with _bounded_receipt_snapshot(self.drainer.vault_root) as conn:
                sequence = self._latest_retained_sequence(conn, now)
                if sequence is None:
                    return None
                row = conn.execute(f"SELECT {_retry_binding(conn)} FROM intake WHERE seq = ?", (sequence,)).fetchone()
                payload = conn.execute("SELECT outcome, error FROM intake WHERE seq = ?", (sequence,)).fetchone()
        except FileNotFoundError:
            return None  # the private owner-path check proved that this vault has no intake database yet
        except (OSError, sqlite3.Error, RuntimeError, OpError) as error:
            raise _scoped_retry_unavailable() from error
        return self._earlier_answer(row, payload, now, details=False)

    def _earlier_answer(self, row: sqlite3.Row, payload: sqlite3.Row | None, now: float, claims_read: bool = False,
                        *, details: bool = True) -> dict[str, Any] | _QueueAgain | _Held | None:
        """Answer a call whose identical save another sign-in sent, from that save's receipt metadata (decision 4).

        A queued or applying save holds the call; a queued save whose login ended with its commit never reached ends
        refused and the call runs. An applied save within its retry window answers "Saved", with its stored outcome
        only for a caller of its client registration that may read stored details (`details`). An unknown save holds
        the call only as its own sender's call is held. Any other save, refused or given up with no effect, lets the
        call run as a new save. No answer that runs nothing is retryable.
        """
        state = row["state"]
        if state == QUEUED and not row["commit_reached"] and self._ended_earlier_login(row):
            return None
        if state in _OPEN_STATES:
            return _Held(_already_sent(queued=state == QUEUED))
        if state == APPLIED and row["finished_at"] is not None and (row["retry_deadline"] or 0.0) > now:
            return self._landed_answer(row, payload, details=details)
        if state == FAILED and row["unresolved_effect"]:
            return self._unknown_answer(row["id"], now, None, claims_read)
        return None

    def _landed_answer(self, row: sqlite3.Row, payload: sqlite3.Row | None, *, details: bool) -> dict[str, Any]:
        """"Saved" for another sign-in's applied save: the state alone, or its outcome where this caller may read it."""
        from .governance import egress, principal
        from .write_intake_kept import already_landed_answer

        landed = already_landed_answer()
        root, who = self.drainer.vault_root, principal.effective_principal()
        reach = _registration_reach(who, details and _stored_details_admitted(root, who))
        if not write_intake_access.in_range(row, reach):
            return landed
        outcome = _applied_result(payload) or {}
        result = egress.postfilter(self.command.name, outcome, root, request_kwargs=self.arguments)
        if not isinstance(result, Mapping) or result != outcome:
            return landed
        # The outcome without the earlier save's reference: that receipt is not this caller's to read.
        return {**{key: value for key, value in result.items() if key != "queued_write"}, **landed}

    def _ended_earlier_login(self, row: sqlite3.Row) -> bool:
        """Whether the earlier queued save's login has ended; if so, end the save as its replay would and record its
        call (decision 4). One session-store read, on this path only. False when the drainer took the row first."""
        from . import auth_sessions as sessions
        from . import write_intake_kept

        try:
            record = json.loads(row["principal"])
            if (not isinstance(record, Mapping)
                    or sessions.background_login_state(restore_principal(record)) is not sessions.OriginLogin.NOT_VALID):
                return False
        except Exception:  # noqa: BLE001 - an unreadable login keeps the earlier save queued
            log.debug("write intake could not read the login of an earlier queued save", exc_info=True)
            return False
        now = time.time()
        refusal = _login_revoked(unverified=False, claimed=row["replay_key"] is not None)

        def end() -> sqlite3.Row | None:
            with _write(self.drainer.vault_root) as conn:
                # Conditional on the row's state and generation: a drainer that took it first wins.
                ended = conn.execute(
                    "UPDATE intake SET state = ?, owner = NULL, error_code = ?, error = ?, updated_at = ?, "
                    "finished_at = ? WHERE id = ? AND state = ? AND generation = ? AND commit_reached = 0 "
                    f"RETURNING {write_intake_access.retry_deadline_sql()} AS deadline, origin, arguments",
                    (FAILED, LOGIN_REVOKED, _report_json(refusal), now, now, row["id"], QUEUED, row["generation"]),
                ).fetchone()
                arguments = json.loads(ended["arguments"]) if ended is not None and ended["arguments"] else None
                if isinstance(arguments, Mapping):
                    # Recorded in the same transaction: the call that runs now closes this row when it lands.
                    write_intake_kept.record_call(conn, arguments, row["id"])
                return ended

        ended = _with_store_retry(end)
        if ended is None:
            return False
        _note_finished(self.drainer.vault_root, ended["origin"], row["id"], ended["deadline"], state=FAILED)
        _note_failed(self.drainer.vault_root)
        return True

    def _unknown_answer(self, intake_id: str, now: float, observed_open: str | None,
                        claims_read: bool, *, owned: bool = False) -> dict[str, Any] | _QueueAgain | _Held | None:
        """An unknown save holds its identical call only while read-first or while a claim of it may still commit.

        Otherwise the call runs as a new save, whose landing closes the row (OpenSpec settle-unknown-save-outcomes,
        decisions 1, 3 and 5). A claim that settled the row answers as the row now stands.
        """
        from . import write_intake_kept, write_intake_unknown

        title = _stored_title(self.arguments, self.command) or ""
        hold = write_intake_unknown.hold_of(self.drainer.vault_root, intake_id, window=self.origin_ttl, now=now,
                                            read_claims=not claims_read)
        if hold == "read_first":
            return _Held(write_intake_kept.held_read_first_refusal(title, ref=ref_for(intake_id) if owned else None))
        if hold == "open":
            return write_intake_kept.not_confirmed_yet(title)
        if hold == "settled":
            return self._stored_answer(now, observed_open, claims_read=True)
        return None

    def _queue_again(self, intake_id: str) -> dict[str, Any]:
        """Queue a gave-up save again for its matching resend, under the same reference, behind every save so far.

        Unless an identical save of another sign-in landed meanwhile: an applied row of the origin within its retry
        window, then the original identity's completed claim, answers "Saved" instead (decision 4).
        """
        from .governance.principal import effective_principal

        landed = self._landed_since_give_up(time.time())
        if landed is not None:
            return landed
        self._take_page_keys()

        # Queueing a save again admits it, so the caller's login passes the same check as a new acceptance.
        # A wrong refusal costs the owner a retryable answer while the failed save stays in view.
        principal = effective_principal()
        _check_admission_authority(principal, accepted=False)
        now = time.time()

        def reopen() -> tuple[sqlite3.Row | None, int | None, bool]:
            from . import write_intake_capacity

            with _write(self.drainer.vault_root) as conn:
                reopened = _requeue_at_tail(conn, intake_id, self.origin, self.origin_ttl, now)
                if reopened:  # The resend names its page anew.
                    self._keep_page_keys(conn, intake_id)
                row = conn.execute(f"SELECT {_retry_binding(conn)}, intake.outcome, intake.error FROM intake "
                                   "WHERE id = ?", (intake_id,)).fetchone()
                if reopened:
                    try:
                        self._enforce_capacity(conn)
                    except _IntakeCapacityRefusal as full:
                        raise (full if row["replay_key"] is None else _undenied(full)) from None
                    write_intake_capacity.forget_unverified(conn, self._login_key, _OPEN_STATES)
                open_row = row is not None and row["state"] in _OPEN_STATES
                return row, _position(conn, row["seq"], self.receipt_scopes) if open_row else None, reopened

        row, position, reopened = _with_store_retry(reopen)
        if reopened:
            self.drainer.note_accepted(self.origin, intake_id)
            _release_admission(principal)
        # Another resend of the same save may have queued it again, or the owner dismissed it, in between.
        if row is None:
            raise _scoped_retry_unavailable()
        if row["state"] in _OPEN_STATES:
            return _receipt(row, position=position, title=self._given_title())
        if row["state"] == APPLIED:
            return self._applied_answer(row["id"], _applied_result(row) or {})
        return _failed_answer(row, row["error"])

    def _applied_answer(self, intake_id: str, outcome: Mapping[str, Any]) -> dict[str, Any]:
        from .governance import egress, principal

        root, who = self.drainer.vault_root, principal.effective_principal()
        if not _stored_details_admitted(root, who):
            return _index_answer(intake_id, APPLIED)
        result = egress.postfilter(self.command.name, outcome, root, request_kwargs=self.arguments)
        if not isinstance(result, Mapping) or result != outcome:
            return _index_answer(intake_id, APPLIED)
        return {**result, "queued_write": {"ref": ref_for(intake_id), "state": APPLIED, "status": COMMITTED}}

    def _accept(self, *, reason: str, started: float, settles_through: ReplayOrigin | None = None,
                hold_head: bool = False) -> dict[str, Any]:
        """Write the receipt. `hold_head` starts it with its commit unconfirmed no more: its own request settles it."""
        from . import write_intake_kept
        from .governance.principal import effective_principal

        principal = effective_principal()
        if settles_through is None:
            verified = _admit_login(principal)
            unreadable = not verified
        else:
            # A save that already ran is not refused at admission: its outcome is unknown, so the login check
            # at release decides who may read its receipt; a full bound on unverified saves can still refuse it.
            state = _admission_state(principal)
            verified = state is auth_sessions.OriginLogin.VALID
            unreadable = state is auth_sessions.OriginLogin.UNREADABLE
        receipt = _with_store_retry(lambda: self._accept_once(reason=reason, started=started,
                                                                     settles_through=settles_through,
                                                                     hold_head=hold_head, verified=verified))
        # The receipt is this caller's own: it was inserted here, or an earlier row of the same login answered.
        ref = (receipt.get("queued_write") or {}).get("ref")
        # Only a save that settles through an earlier claim may have run; any other accepted save is queued.
        saved = (ref.removeprefix(REF_PREFIX), write_intake_kept.titled(self.arguments),
                 settles_through is not None) if ref else None
        if saved is not None and (delivery := _RECEIPT_DELIVERY.get()) is not None:
            delivery.accepted_save = saved
        try:
            _release_admission(principal,
                               unverified=(self.drainer.vault_root, self._login_key) if unreadable else None)
        except _StatusUnavailable as error:
            raise (_name_receipt(error, *saved) if saved is not None else error) from None
        return receipt

    def _accept_source(self, call: Callable[[], Any]) -> dict[str, Any]:
        from . import write_intake_inputs as inputs
        from .client_artifacts import fetch_budget
        from .commands import validate_fetched_source_admission
        from .governance.principal import effective_principal

        vault_root = self.drainer.vault_root
        try:
            with _bounded_receipt_snapshot(vault_root, seconds=_ATTACHMENT_RECEIPT_SQL_SECONDS) as conn:
                previous = inputs.exact_source_receipt(conn, self.origin)
                has_receipts = previous is not None or inputs.has_source_receipts(conn)
                retained_bytes = inputs.preparation_bytes(conn) if has_receipts else 0
        except FileNotFoundError:
            previous, has_receipts, retained_bytes = None, False, 0
        if previous is not None:
            return self._source_receipt(previous)
        if self.source_mode == "recover" and not has_receipts:
            self.drainer.note_no_source_receipts()
            return call()
        # A fetched Source is refused retryably while its login check cannot finish: no link is fetched for a login
        # that the issuer has not verified, and the receipt keeps no signed link that a replay could fetch later.
        _check_admission_authority(effective_principal(), accepted=False)
        validate_fetched_source_admission(self.arguments)
        max_bytes = fetch_budget().max_total_bytes
        if self.source_mode == "recover" or retained_bytes > 0:
            # Verify a renewed handle even while its original already uses the intake allowance.
            with inputs.borrow_source(vault_root, self.arguments["files"]) as borrowed:
                if borrowed.files:
                    manifest = inputs.Preparation("", borrowed.files).manifest(borrowed.refusals)
                    replay = inputs.source_replay(self.arguments, manifest)
                    if (winner := self._link_source_alias(self._source_content_key(replay.content_identity))) is not None:
                        return self._source_receipt(winner)
                if self.source_mode == "recover" or not borrowed.files:
                    with inputs.source_attempt(vault_root, borrowed):
                        return call()
                return self._hold_source_inputs(call, max_bytes, borrowed=borrowed)
        return self._hold_source_inputs(call, max_bytes)

    def _hold_source_inputs(self, call: Callable[[], Any], max_bytes: int, *, borrowed=None) -> dict[str, Any]:
        from . import source_capture
        from . import write_intake_inputs as inputs

        vault_root = self.drainer.vault_root
        with prepare_attached_source(vault_root, self.arguments["files"], max_bytes=max_bytes,
                                     max_preparations=2, borrowed=borrowed,
                                     limits=self.drainer.capacity_limits) as (preparation, refusals):
            manifest = preparation.manifest(refusals)
            if not preparation.files:
                # Format the same per-file refusals as an ordinary Source capture, with nothing to commit.
                with inputs.source_attempt(vault_root, manifest):
                    return call()
            if (expected := self.arguments.get("expected_sha256")) is not None:
                source_capture.verify_sha256(expected, preparation.files[0].sha256)
            replay = inputs.source_replay(self.arguments, manifest)
            return self._publish_source(preparation, manifest, replay.arguments, self._source_content_key(replay.content_identity),
                                        started=time.monotonic())

    def _source_content_key(self, identity: Mapping[str, Any]) -> str:
        from .writer_lease import replay_origin

        content = replay_origin(self.command, (self.drainer.vault_root, self.source_schema), {**identity, **self.control})
        if content is None:
            raise _scoped_retry_unavailable()
        return content.intake_key

    def _link_source_alias(self, content: str) -> str | None:
        from . import write_intake_inputs as inputs

        with _bounded_attachment_receipt_write(self.drainer.vault_root) as conn:
            winner = inputs.bind_source_receipt(conn, self.origin, content, None)
            if winner is not None:
                self._require_source_binding(conn, winner)
            return winner

    def _require_source_binding(self, conn: sqlite3.Connection, intake_id: str) -> None:
        binding = conn.execute("SELECT principal FROM intake WHERE id = ?", (intake_id,)).fetchone()
        if not write_intake_access.exact_lookup_matches(conn, binding, self.principal, self.receipt_scopes):
            raise _receipt_unavailable()

    def _source_receipt(self, intake_id: str, *, accepted: bool = False) -> dict[str, Any]:
        from .governance.principal import effective_principal

        if not accepted:
            self._check_receipt_access(before_read=True)
        with _bounded_receipt_snapshot(self.drainer.vault_root, seconds=_ATTACHMENT_RECEIPT_SQL_SECONDS) as conn:
            self._require_source_binding(conn, intake_id)
            row = conn.execute(f"SELECT {_retry_binding(conn)}, intake.outcome, intake.error FROM intake WHERE id = ?",
                               (intake_id,)).fetchone()
        if accepted:
            _release_admission(effective_principal())
        else:
            self._check_receipt_access()
        if row["state"] in _OPEN_STATES:
            return _receipt(row, position=None)
        if row["state"] == APPLIED:
            return self._applied_answer(row["id"], _applied_result(row) or {})
        if row["state"] == FAILED:
            if row["queues_again"]:
                return self._queue_again(row["id"])
            return _failed_answer(row, row["error"])
        raise _scoped_retry_unavailable()

    def _publish_source(self, preparation, manifest, arguments, content: str, *, started: float,
                        passed_claim: str | None = None) -> dict[str, Any]:
        from . import write_intake_capacity
        from . import write_intake_inputs as inputs
        from .governance.principal import effective_principal

        _check_admission_authority(effective_principal(), accepted=False)
        intake_id = uuid.uuid4().hex
        now, inserted = time.time(), False
        conflict = None
        self._take_page_keys()
        self.drainer.begin_insert()
        try:
            with _bounded_attachment_receipt_write(self.drainer.vault_root) as conn:
                winner = inputs.bind_source_receipt(conn, self.origin, content, intake_id)
                if winner != intake_id:
                    # Do not create an alias to another login's receipt.
                    assert winner is not None
                    self._require_source_binding(conn, winner)
                else:
                    claimed = self._insert_row(conn, intake_id, now, "before_dispatch", encoded=_json(arguments),
                                               title=_stored_title(arguments, self.command), passed_claim=passed_claim)
                    if claimed is not None:
                        raise _RetainedAttachmentClaim(_retained_claim(conn, claimed, now))
                    conn.execute("UPDATE intake SET input_manifest = ? WHERE id = ?", (_json(manifest), intake_id))
                    inputs.transfer_preparation(conn, preparation.key, intake_id,
                                                retained_bytes=sum(file.size for file in preparation.files.values()))
                    self._enforce_capacity(conn)
                    write_intake_capacity.forget_unverified(conn, self._login_key, _OPEN_STATES)
                    inserted = True
            if inserted:
                self.drainer.note_accepted(self.origin, intake_id)
        except _RetainedAttachmentClaim as retained:
            conflict = retained.claim
        finally:
            self.drainer.end_insert()
        if conflict is not None:
            answer = self._answer_retained_claim(conflict, verified=True)
            if answer is not None:
                return answer
            if passed_claim is not None:
                raise _scoped_retry_unavailable()
            return self._publish_source(preparation, manifest, arguments, content,
                                        started=started, passed_claim=conflict.id)
        if inserted:
            write_intake_bound_target.note_accepted(self.page_keys)
            _journal_queued(self, intake_id, "before_dispatch", started)
        return self._source_receipt(winner, accepted=inserted)

    def _accept_once(self, *, reason: str, started: float, settles_through: ReplayOrigin | None = None,
                     hold_head: bool = False, verified: bool, passed_claim: str | None = None) -> dict[str, Any]:
        # `run` holds this send in flight, so no resend runs between the insert and the index entry;
        # the insert count keeps a later save behind it in the same gap.
        self._take_page_keys()
        self.drainer.begin_insert()
        try:
            try:
                receipt, inserted = self._insert(reason, create=False, settles_through=settles_through,
                                                 hold_head=hold_head, verified=verified, passed_claim=passed_claim)
            except FileNotFoundError:
                # The first acceptance on this vault creates the store.
                receipt, inserted = self._insert(reason, create=True, settles_through=settles_through,
                                                 hold_head=hold_head, verified=verified, passed_claim=passed_claim)
            if inserted is not None:
                self.drainer.note_accepted(
                    self.origin, inserted, legacy_alias=write_intake_access.may_need_alias(self.principal),
                )
        finally:
            self.drainer.end_insert()
        if isinstance(receipt, _RetainedClaim):
            retained = self._answer_retained_claim(receipt, verified=verified)
            if retained is None and passed_claim is None:
                # The retained row answered no claim: its save ended unresolved, or another sign-in's login ended
                # before it ran (OpenSpec settle-unknown-save-outcomes, decisions 1 and 4). Queue past it, once.
                return self._accept_once(reason=reason, started=started, settles_through=settles_through,
                                         hold_head=hold_head, verified=verified, passed_claim=receipt.id)
            if retained is None:
                raise _scoped_retry_unavailable()
            return retained
        if inserted is not None:
            write_intake_bound_target.note_accepted(self.page_keys)
            _journal_queued(self, inserted, reason, started)
        return receipt

    def _answer_retained_claim(self, claim: _RetainedClaim, *, verified: bool) -> dict[str, Any] | None:
        _refuse_unverified_resend(verified)
        try:
            return self._known_answer(claim.id, claim.state, checked_at=claim.checked_at, during_admission=True)
        except (OpError, _HeldDuringAdmission):
            raise
        except Exception as error:  # noqa: BLE001 - a retained claim must never fall through to execution
            raise _scoped_retry_unavailable() from error

    def _insert(
        self, reason: str, *, create: bool, settles_through: ReplayOrigin | None = None, hold_head: bool = False,
        verified: bool, passed_claim: str | None = None,
    ) -> tuple[dict[str, Any] | _RetainedClaim, str | None]:
        intake_id = uuid.uuid4().hex
        try:
            return self._insert_held(intake_id, reason, create, settles_through, hold_head, verified, passed_claim)
        except BaseException:
            with _RUNNING_RECEIPTS_LOCK:
                _RUNNING_RECEIPTS.discard(intake_id)
            raise

    def _insert_held(
        self, intake_id: str, reason: str, create: bool, settles_through: ReplayOrigin | None, hold_head: bool,
        verified: bool, passed_claim: str | None = None,
    ) -> tuple[dict[str, Any] | _RetainedClaim, str | None]:
        from . import write_intake_capacity

        now = time.time()
        with ExitStack() as transaction:
            conn = transaction.enter_context(_write(self.drainer.vault_root, create=create))
            if verified:
                # The issuer answered for this login, so its earlier saves no longer count against the unverified bound.
                write_intake_capacity.forget_unverified(conn, self._login_key, _OPEN_STATES)
            row = conn.execute(
                f"SELECT {_retry_binding(conn)} FROM intake WHERE origin = ? AND state IN (?, ?)",
                (self.origin, *_OPEN_STATES),
            ).fetchone()
            if row is not None:
                note_resend()
                _refuse_unverified_resend(verified)
                if not write_intake_access.row_matches(row, self.receipt_scopes):
                    raise _receipt_unavailable()
                return _receipt(row, position=_position(conn, row["seq"], self.receipt_scopes),
                                title=self._given_title()), None
            claimed = self._insert_row(conn, intake_id, now, reason, encoded=self._stored_arguments(settles_through),
                                       title=_stored_title(self.arguments, self.command), passed_claim=passed_claim)
            if claimed is not None:
                try:
                    # Read a competing terminal's payload only through the
                    # scoped retry path, after this transaction closes.
                    retained = _retained_claim(conn, claimed, now)
                    transaction.close()
                except (OSError, sqlite3.Error) as error:
                    raise _scoped_retry_unavailable() from error
                return retained, None
            self._enforce_capacity(conn)
            if not verified:
                self._hold_unverified(conn, intake_id)
            if settles_through is not None:
                _add_replay_key(conn)
                # The identical claim may already have written, so the receipt starts as commit unconfirmed. One
                # whose own request still runs here starts open: a request refused before its commit is replayed.
                conn.execute("UPDATE intake SET replay_key = ?, replay_digest = ?, commit_reached = ? WHERE id = ?",
                             (settles_through.key, settles_through.digest, 0 if hold_head else 1, intake_id))
            if hold_head:
                # Before the commit, so the drainer cannot claim the row between its insert and this mark.
                with _RUNNING_RECEIPTS_LOCK:
                    _RUNNING_RECEIPTS.add(intake_id)
            row = conn.execute("SELECT * FROM intake WHERE id = ?", (intake_id,)).fetchone()
            # A position counts this login's other open saves, which a login the issuer could not verify may not learn.
            counted = verified and not self.early
            position = _position(conn, row["seq"], self.receipt_scopes) if counted else None
            return _receipt(row, position=position, unverified=not verified, title=self._given_title()), intake_id

    def _stored_arguments(self, settles_through: ReplayOrigin | None) -> str:
        """The arguments the receipt keeps; a fetched Source that settles through its identical claim drops its links.

        Its replay names that claim by the claim's own digest, and the commit-unconfirmed start lets it only read
        the claim's outcome, so it never runs the capture or fetches a link.
        """
        if settles_through is None or self.source_schema is None:
            return self.encoded
        from .write_intake_inputs import without_download_links

        return _json(without_download_links(self.arguments))

    @property
    def _login_key(self) -> str:
        """The key under which `write_intake_capacity` bounds this login's saves stored before it is verified."""
        return write_intake_access.recorded_scope(self.principal)

    def _hold_unverified(self, conn: sqlite3.Connection, intake_id: str) -> None:
        from . import write_intake_capacity

        if not write_intake_capacity.hold_unverified(conn, intake_id, self._login_key, _OPEN_STATES):
            raise _UnverifiedCapacityRefusal(
                "WRITE_INTAKE_BUSY", "the save queue holds as many saves from this login as it keeps before the "
                "service verifies the login",
                "Retry the same request after the service verifies this login or finishes its earlier saves.",
                details={"status": "retryable", "committed": False, "cause": "write_intake_unverified_full"},
            )

    def _enforce_capacity(self, conn: sqlite3.Connection) -> None:
        from . import write_intake_capacity

        limits = self.drainer.capacity_limits
        if limits is None:
            return
        try:
            fits = write_intake_capacity.fits(conn, max_open=limits.max_open, max_bytes=limits.max_bytes)
        except write_intake_capacity.CapacityNotReady:
            raise _intake_capacity_refusal(ready=False) from None
        if not fits:
            raise _intake_capacity_refusal(ready=True)

    def _insert_row(
        self, conn: sqlite3.Connection, intake_id: str, now: float, reason: str, *, encoded: str, title: str | None,
        passed_claim: str | None = None,
    ) -> int | None:
        """Insert the row, or return the sequence of a retained retry claim without inserting.

        `passed_claim` names a retained row that its answer read as no claim; it alone does not stop the insert.
        """
        # Only the create path runs the schema, so an existing store from before the marker gains it here.
        _add_declaration_marker(conn)
        _add_retry_indexes(conn)
        try:
            claimed = write_intake_access.latest_retained_retry_sequence(conn, self.origin, now)
        except (OSError, sqlite3.Error) as error:
            raise _scoped_retry_unavailable() from error
        if claimed is not None and (passed_claim is None or conn.execute(
                "SELECT id FROM intake WHERE seq = ?", (claimed,)).fetchone()[0] != passed_claim):
            return claimed
        if not write_intake_access.indexed(conn):
            if conn.execute("SELECT 1 FROM intake LIMIT 1").fetchone() is None:
                write_intake_access.ensure_index(conn)
            else:
                # A legacy backfill belongs to the budgeted preparation path.
                self.drainer.mark_scope_index_needed()
        _add_turn_effect(conn)
        seq = conn.execute(
            "INSERT INTO intake (id, origin, origin_ttl, command, arguments, principal, surface, state, "
            "accepted_at, updated_at, next_attempt_at, error_code, declaration_change, turn_effect) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                intake_id, self.origin, self.origin_ttl, self.command.name, encoded,
                _json(self.principal), _json(self.surface) if self.surface else None,
                QUEUED, now, now, now, reason, int(may_change_declaration(self.command, self.arguments)),
                turn_effect(self.command, self.arguments),
            ),
        ).lastrowid
        if self.through_claim is not None:
            _add_replay_key(conn)
            conn.execute("UPDATE intake SET replay_key = ?, replay_digest = ?, replay_runs = 1 WHERE seq = ?",
                         (self.through_claim.key, self.through_claim.digest, seq))
        self._keep_page_keys(conn, intake_id)
        if title is not None:
            _add_titles(conn)
            conn.execute("INSERT INTO intake_titles (seq, title) VALUES (?, ?)", (seq, title))
        return None


_STORE_RETRIES = 5


def _add_retry_indexes(conn: sqlite3.Connection) -> None:
    # Startup seeks by expiry, while a resend after dismissal seeks by origin first.
    conn.execute(f"CREATE INDEX IF NOT EXISTS {write_intake_access.RETRY_DEADLINE_INDEX} "
                 "ON intake(finished_at + origin_ttl)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS {write_intake_access.RETRY_ORIGIN_INDEX} "
                 "ON intake(origin, finished_at + origin_ttl)")


def _install_kept_schema(vault_root: Path) -> bool:
    """Bring an existing store to the kept schema; a store created later gets it at creation."""
    from . import write_intake_kept

    # One scan per new index on a legacy store; later opens find the schema current with two point reads.
    deadline = time.monotonic() + _STORE_TIMEOUT_SECONDS
    try:
        with _write(vault_root, deadline=deadline, work_deadline=deadline) as conn:
            write_intake_kept.ensure_schema(conn)
    except FileNotFoundError:
        pass
    return True


@contextmanager
def _attachment_intake_schema(vault_root: Path) -> Iterator[sqlite3.Connection]:
    from . import write_intake_inputs as inputs

    def write(*, create: bool):
        seconds = _STORE_TIMEOUT_SECONDS if create else _ATTACHMENT_PREPARATION_SQL_SECONDS
        deadline = time.monotonic() + seconds
        return _write(vault_root, create=create, deadline=deadline, work_deadline=deadline)

    with ExitStack() as active:
        try:
            conn = active.enter_context(write(create=False))
        except FileNotFoundError:
            conn = active.enter_context(write(create=True))
        if "input_manifest" not in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}:
            conn.execute("ALTER TABLE intake ADD COLUMN input_manifest TEXT")
        inputs.install_capacity(conn)
        yield conn


@contextmanager
def prepare_attached_source(
    vault_root: Path, files: list[Mapping[str, object]], *, max_bytes: int, max_preparations: int, borrowed=None,
    limits: _AdmissionLimits | None = None,
):
    """Stage originals under a charged preparation in the existing intake store."""
    from . import write_intake_capacity
    from . import write_intake_inputs as inputs

    def begin(key: str) -> None:
        with _attachment_intake_schema(vault_root) as conn:
            if limits is not None and not write_intake_capacity.ready(conn):
                raise _intake_capacity_refusal(ready=False)
            inputs.begin_preparation(conn, key, now=time.time(), max_preparations=max_preparations)

    def reserve(key: str, size: int) -> None:
        deadline = time.monotonic() + _ATTACHMENT_PREPARATION_SQL_SECONDS
        with _write(vault_root, deadline=deadline, work_deadline=deadline) as conn:
            if limits is not None:
                try:
                    retained = write_intake_capacity.usage(conn).retained_bytes
                except write_intake_capacity.CapacityNotReady:
                    raise _intake_capacity_refusal(ready=False) from None
                if retained + size > limits.max_bytes:
                    raise _intake_capacity_refusal(ready=True)
            inputs.reserve_bytes(conn, key, size, max_bytes=max_bytes)

    def discard(directory: Path) -> None:
        key = directory.name
        deadline = time.monotonic() + _ATTACHMENT_RELEASE_SQL_SECONDS
        with _store(vault_root, mode="read", deadline=deadline) as conn:
            unclaimed = inputs.preparation_is_unclaimed(conn, key)
        if unclaimed:
            inputs.remove_preparation_files(directory)
            deadline = time.monotonic() + _ATTACHMENT_RELEASE_SQL_SECONDS
            with _write(vault_root, deadline=deadline, work_deadline=deadline) as conn:
                inputs.release_preparation(conn, key)

    if borrowed is None:
        with inputs.prepare_source(vault_root, files, begin=begin, reserve=reserve, discard=discard) as prepared:
            yield prepared
    else:
        with inputs.prepare(vault_root, lambda _directory: borrowed.files, begin=begin, reserve=reserve,
                            discard=discard) as prepared:
            yield prepared, borrowed.refusals


def _reclaim_source_inputs(vault_root: Path, *, lock_timeout: float = 0) -> None:
    from . import private_state
    from . import write_intake_inputs as inputs

    try:
        with _bounded_receipt_snapshot(vault_root) as conn:
            keys = inputs.reclaimable_preparations(conn, abandoned_before=time.time() - _ATTACHMENT_PREPARATION_GRACE,
                                                   limit=_ATTACHMENT_RECLAIM_BATCH)
        if not keys:
            return
        store = private_state.store(vault_root, reserved_paths.WRITE_INTAKE_INPUTS_DIRNAME)
    except (OSError, sqlite3.Error, OpError):
        return
    for key in keys:
        try:
            with inputs.preparation_lock(store, key, timeout=lock_timeout):
                with _bounded_receipt_snapshot(vault_root) as conn:
                    if not inputs.reclaimable_preparation(conn, key):
                        continue
                inputs.remove_preparation_files(store / key)
                deadline = time.monotonic() + _ATTACHMENT_RELEASE_SQL_SECONDS
                with _write(vault_root, deadline=deadline, work_deadline=deadline) as conn:
                    inputs.release_committed_preparation(conn, key)
                    inputs.release_preparation(conn, key)
        except (OSError, sqlite3.Error, OpError, ValueError):
            # Keep the charge as evidence when ownership or removal could not be proved.
            log.debug("could not reclaim an intake attachment preparation", exc_info=True)


def _has_retry_index(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_schema WHERE name = ?",
                        (write_intake_access.RETRY_DEADLINE_INDEX,)).fetchone() is not None


def _load_recent_unresolved(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    # Read every binding that no window ends, as the projection's unbounded expiry does.
    return conn.execute(
        f"SELECT origin, id, {write_intake_access.unresolved_effect_sql()} "
        f"OR {write_intake_access.queues_again_sql()} AS unresolved "
        "FROM intake INDEXED BY intake_state WHERE state = 'failed' ORDER BY seq DESC LIMIT ?",
        (_UNRESOLVED_CACHE_LIMIT + 1,),
    ).fetchall()


def _load_origins(conn: sqlite3.Connection, now: float, *, include_failures: bool) -> list[sqlite3.Row]:
    deadline = write_intake_access.retry_deadline_sql()
    fields = f"seq, id, origin, state, {deadline} AS retry_deadline"
    terminals = ("finished_at + origin_ttl > ? AND origin IS NOT NULL AND NOT "
                 + write_intake_access.unresolved_effect_sql())
    parameters = (*_OPEN_STATES, now)
    if not include_failures:
        # Legacy idle startup uses the state index. Its first save installs the expiry index.
        terminals = "state = ? AND " + terminals
        parameters = (*_OPEN_STATES, APPLIED, now)
    return conn.execute(
        f"SELECT {fields} FROM intake WHERE state IN (?, ?) "
        f"UNION ALL SELECT {fields} FROM intake WHERE {terminals}", parameters,
    ).fetchall()


def _with_store_retry(operation: Callable[[], Any]) -> Any:
    """Run one intake-store operation, retrying a busy private-state identity domain briefly.

    Every open of the store takes its reserved-identity domain for milliseconds; a drainer
    pass and an acceptance can meet there. That contention must not refuse a save.
    """
    for attempt in range(_STORE_RETRIES):
        try:
            return operation()
        except OpError as error:
            if error.code != "MUTATION_BUSY" or attempt == _STORE_RETRIES - 1:
                raise
            time.sleep(0.05 * (attempt + 1))
    raise AssertionError("unreachable")


def _journal_queued(admission: Admission, intake_id: str, reason: str, started: float) -> None:
    from . import writer_lease

    try:
        writer_lease.get_manager()._record_mutation_journal(  # noqa: SLF001
            request_id=str(admission.control.get("mutation_request_id") or intake_id),
            command=admission.command.name,
            receipt=intake_id[:16],
            outcome="queued",
            error_code=reason,
            duration_ms=round((time.monotonic() - started) * 1000, 2),
            scope=admission.control.get("implicit_idempotency_scope")
            or admission.control.get("idempotency_principal_scope"),
            targets=[str(admission.drainer.vault_root)],
            boundary_timing=(None, None),
        )
    except Exception:  # noqa: BLE001 - the journal is observability; the save is already held
        log.debug("write intake journal row failed", exc_info=True)


def _position(conn: sqlite3.Connection, seq: int, scopes: write_intake_access.Scopes) -> int | None:
    """Count visible open saves in arrival order up to and including this save.

    Later saves from other logins can run first.
    """
    if scopes is None:
        return conn.execute(
            "SELECT COUNT(*) FROM intake WHERE state IN (?, ?) AND seq <= ?", (*_OPEN_STATES, seq)
        ).fetchone()[0]
    if not write_intake_access.indexed(conn) or not write_intake_access.complete_coverage(conn, scopes):
        return None
    per_state = [sum(conn.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM intake_scoped_receipts WHERE receipt_scope = ? AND state = ? "
        "AND seq <= ? LIMIT ?)", (scope, state, seq, _LIST_LIMIT + 1),
    ).fetchone()[0] for scope in scopes) for state in (*_OPEN_STATES, FAILED)]
    return sum(per_state[:len(_OPEN_STATES)]) if sum(per_state) <= _LIST_LIMIT else None


def _receipt(
    row: sqlite3.Row, *, position: int | None, unverified: bool = False, title: str | None = None,
) -> dict[str, Any]:
    """The queued answer. `title` is the one the caller's own call gave a note, so a caller who holds several
    receipts can tell which is which; a call with no title of its own leaves the answer as it was."""
    ref = ref_for(row["id"])
    waiting = row["state"] == QUEUED and not row["commit_reached"]
    # A row with the key of an earlier claim: that claim was open, unknown or unread, so it may hold the save already.
    claimed = "replay_key" in row.keys() and row["replay_key"] is not None
    held = f"\u201c{title}\u201d" if title else "this save"
    summary = (f"Evermatter accepted {held} and is holding it durably." if waiting
               else "Accepted. The commit is unconfirmed.")
    if unverified:
        # A lookup from this login is refused until the issuer confirms it, so the reply says what the save waits for.
        summary += " It runs once Evermatter confirms the sign-in that sent it."
    summary += " Check the receipt for its outcome."
    return {
        "success": True,
        "state": QUEUED,
        "committed": False if waiting and not claimed else None,
        "user_summary": summary,
        "queued_write": {
            "ref": ref, "status": ACCEPTED, "position": position, "accepted_at": _iso(row["accepted_at"]),
            **({"title": title} if title else {}),
        },
        "route": {"tool": "review_memory", "args": {"mode": MODE, "ref": ref}},
    }


def _index_answer(intake_id: str, state: str, *, committed: bool | None = None) -> dict[str, Any]:
    """A resend of a known save returns its reference even when the outcome cannot be read."""
    ref = ref_for(intake_id)
    route = {"tool": "review_memory", "args": {"mode": MODE, "ref": ref}}
    if state == FAILED:
        return {
            "success": False,
            "state": FAILED,
            "committed": committed,
            "user_summary": ("Saved earlier from the queue. Check the receipt for the follow-up failure."
                             if committed is True else
                             "The earlier queued save failed. Check its receipt before sending it again."),
            "queued_write": {"ref": ref, "state": FAILED, "status": FAILED},
            "route": route,
        }
    if state == APPLIED:
        # Applied means the queued replay committed, whichever path read the state.
        return {
            "success": True,
            "committed": True,
            "user_summary": "The earlier save settled. Check the receipt when its full result is available.",
            "queued_write": {"ref": ref, "state": APPLIED, "status": COMMITTED},
            "route": route,
        }
    return {
        "success": True,
        "state": QUEUED,
        "committed": None,
        "user_summary": "Accepted. The commit is unconfirmed. Check the receipt for its outcome.",
        "queued_write": {"ref": ref, "status": ACCEPTED},
        "route": route,
    }


def _failed_answer(row: sqlite3.Row, error: str | None) -> dict[str, Any]:
    """Answer a resend of a failed save from its retry binding row and stored refusal."""
    touched(row["id"])
    if row["error_code"] == write_intake_access.CONFIRMED_CLEANUP:
        return _index_answer(row["id"], FAILED, committed=True)
    if row["unresolved_effect"]:
        return _index_answer(row["id"], FAILED)
    failure = json.loads(error) if error else {}
    committed = write_intake_access.failure_commit_status(failure)
    if row["error_code"] == write_intake_access.COMMITTED_FAILURE_CODE and committed is True:
        # An older cleanup error does not prove the requested write was its batch.
        committed = None
    answer = _index_answer(row["id"], FAILED, committed=committed)
    if row["error_code"] == INCOMPLETE_SAVE:
        answer["user_summary"] = "The earlier queued save is incomplete. Check its receipt for what is missing."
    return answer


def admission(command: Any, injected: tuple[Any, ...], kwargs: Mapping[str, Any]) -> Admission | None:
    """The intake admission for one dispatched call, or ``None`` when the intake does not apply."""
    if _REPLAY.get() is not None or _REDEEM.get() is not None or _UNQUEUED.get():
        return None
    if not (getattr(command, "busy_intake", False) or getattr(command, "receipted_intake", False)) or not injected:
        return None
    from . import writer_lease
    from .commands import (
        accepted_before_dispatch,
        busy_intake_applies,
        declared_refusal_before_queueing,
        invocation_is_read_only,
        receipted_intake_applies,
        refusal_before_queueing,
    )
    from .governance import principal as principal_module
    from .governance.egress import SelectorCoverageError
    from .governance.raw_protection import is_owner

    control_names = writer_lease.invoke_control_arguments()
    arguments = {key: value for key, value in kwargs.items() if key not in control_names}
    delivery = _RECEIPT_DELIVERY.get()
    source_mode: SourceIntakeMode = "off"
    if (command.name == "capture_source" and len(injected) > 1 and delivery is not None and delivery.source_mode != "off"
            and kwargs.get("implicit_idempotency_scope") and not kwargs.get("idempotency_key")):
        from .write_intake_inputs import fetched_source_request

        if fetched_source_request(arguments):
            source_mode = delivery.source_mode
    try_early = (delivery is not None and delivery.managed_receipts and accepted_before_dispatch(command, arguments)
                 and kwargs.get("implicit_idempotency_scope") and not kwargs.get("idempotency_key"))
    drainer = drainer_for(injected[0])
    if source_mode == "recover" and drainer is not None and not drainer.may_hold_source_receipts():
        # Recovery settles only receipts that an earlier `accept` run left; with none, the save runs as before.
        source_mode = "off"
    if drainer is None and not try_early and source_mode == "off":
        return None
    try:
        if invocation_is_read_only(command, arguments):
            return None
    except SelectorCoverageError:
        return None
    who = principal_module.current_principal()
    principal = principal_record(who)
    claim_only = who is not None and who.verified_authorization_session is not None and is_owner(who)
    if not claim_only and (principal is None or not write_intake_access.scopes(principal)):
        return None
    early_shape = try_early or source_mode != "off"
    eligible = bool(principal and early_shape and principal.get("remote_owner") and principal.get("receipt_family"))
    if drainer is None:
        if eligible or claim_only and early_shape:
            raise _scoped_retry_unavailable()
        return None
    try:
        # JSON mode: a typed argument (an MCP operation model) is stored as the JSON it came from.
        jsonable = to_jsonable_python(arguments)
        encoded = _json(jsonable)
    except (TypeError, ValueError):
        return None
    if len(encoded.encode("utf-8")) > MAX_ARGUMENT_BYTES:
        return None
    queues = busy_intake_applies(command, jsonable)
    if not queues and not receipted_intake_applies(command, jsonable):
        return None
    if not (source_mode != "off" and (eligible or claim_only)) and not writer_lease.rerun_safe(command, jsonable):
        # A replay would fetch the caller's temporary file links again, or find them expired; such
        # a save keeps today's busy refusal and full wait, so only its caller retries it.
        return None
    control = {key: kwargs[key] for key in control_names if key in kwargs}
    if command.name == "edit_memory":
        from .edit_operations import normalize_edit_surface_arguments

        try:
            normalize_edit_surface_arguments(arguments)
        except ValueError:
            return None  # the dispatcher refuses this edit by name, before any effect
    try:
        # The queue's own rows keep the identity of the JSON as it came, not the claim's (`Admission.claimed`).
        origin = writer_lease.replay_origin(command, injected, {**jsonable, **control})
    except Exception:  # noqa: BLE001 - a call whose identity cannot be derived runs as before
        if eligible:
            raise _scoped_retry_unavailable() from None
        log.debug("write intake could not derive the identity of a %s save", command.name, exc_info=True)
        return None
    if origin is None:
        if eligible:
            raise _scoped_retry_unavailable()
        # Without an idempotency identity a resend cannot be told from a new save, so each resend
        # would queue another copy; such a caller keeps today's busy refusal.
        return None
    return Admission(
        drainer=drainer,
        command=command,
        encoded=encoded,
        control=control,
        principal=principal or {},
        surface=surface_record(),
        origin=origin.intake_key,
        origin_ttl=origin.expires_after,
        refusal=None if claim_only else refusal_before_queueing(command, drainer.vault_root, jsonable),
        declared_refusal=None if claim_only else (
            lambda: declared_refusal_before_queueing(command, jsonable, drainer.vault_root)
        ),
        arguments=jsonable,
        claim_only=claim_only,
        early=eligible,
        claimed=partial(writer_lease.claimed_origin, command, injected, {**arguments, **control}),
        receipt_only=not queues,
        source_schema=injected[1] if source_mode != "off" and eligible else None,
        source_mode=source_mode if eligible else "off",
    )


# --------------------------------------------------------------------------- unsettled saves


@dataclass
class ReceiptDelivery:
    """Shared by a transport call and its worker thread until the reply can leave."""

    receipt: bool = False
    admission: bool = False
    #: The vault and login key of a reply that accepts a new save whose admission check could not finish.
    #: The reply names only that save.
    unverified: tuple[Path, str] | None = None
    #: A release check verified that login and cleared its marks; `release_receipt` checks twice, and one clear does.
    unverified_cleared: bool = False
    #: The vault and caller scopes whose `unsettled_writes` block the reply carries after release.
    unsettled: tuple[Path, tuple[str, ...]] | None = None
    #: That block rides on a committed save's reply, so its login check gets a save's allowance.
    committed_save: bool = False
    #: When that check must have ended. `release_receipt` checks twice, and both share it.
    save_release_deadline: float | None = None
    #: The caller's block as the intake holds it, when it went into a reply that no login check follows.
    unsettled_read: dict[str, Any] | None = None
    #: A compact recall settled both of its save notices (`write_intake_recall`): the transport adds this block, or the
    #: unknown one, reads neither notice again, and so sends no text that the reply has no room for.
    recall_settled: bool = False
    recall_block: dict[str, Any] | None = None
    reference_started: float | None = None
    reference_found: bool = False
    stored_details: bool = False
    #: The reply's save notice names failed saves; this is the notice without the names, which the
    #: transport puts in its place when its final login check cannot release them.
    notice_without_names: str | None = None
    #: What to do once when the names do not leave (`write_intake_notice.names_withheld`).
    on_names_withheld: Callable[[], None] | None = None
    #: The receipt (intake id, title, whether the save may have run) that this request wrote for its own save. A
    #: refusal of the login check that follows names it, so the sender can read the receipt once the login can be checked.
    accepted_save: tuple[str, str | None, bool] | None = None
    reference_renderer: Callable[[Any], Any] | None = None
    read_reservation: write_intake_access._ReferenceIssuerReservation | None = None
    counts: bool = False
    #: The intake ids of the saves that this call resent or settled: its notice names them whatever their age.
    touched: set[str] = field(default_factory=set)
    #: The fields of a reply that state receipt counts outside `write_intake`, as they read without them. The
    #: transport puts them in place when its final login check cannot release the counts.
    reply_without_counts: dict[str, Any] | None = None
    defer_diagnostics: bool = False
    #: An exact lookup could not open the store before reading its row.
    unchecked: bool = False
    managed_receipts: bool = False
    source_mode: SourceIntakeMode = "off"

    @property
    def needs_release(self) -> bool:
        return self.receipt or self.unsettled is not None or self.notice_without_names is not None

    @property
    def lists_receipts(self) -> bool:
        """Whether the call read the saves list, whatever else its tool can do.

        A read of the counts alone does not say so: a settings change reads them for its reply after it ran.
        """
        return self.read_reservation is not None and not self.counts

    @property
    def uses_bounded_issuer(self) -> bool:
        return self.admission or self.read_reservation is not None

    def pending_unsettled(self) -> dict[str, Any] | None:
        if self.unsettled is None:
            return None
        if self.recall_settled:
            return self.recall_block
        block = _pending_unsettled(*self.unsettled)
        return block if self.committed_save or block is None else for_recall(block)

    def check_release(self, principal: RequestPrincipal, *, has_unsettled: bool) -> bool:
        """Check transport release after the reply and any `unsettled_writes` block have been prepared."""
        if not has_unsettled and not self.receipt:
            return False
        if self.admission:
            state = _admission_state(principal)
            if self.unverified is not None and state is auth_sessions.OriginLogin.UNREADABLE:
                # The save's own receipt still leaves; an `unsettled_writes` block is added as unknown.
                return False
            try:
                _require_login(state, write=True, accepted=True)
            except _StatusUnavailable as error:
                if self.accepted_save is not None:
                    _name_receipt(error, *self.accepted_save)
                raise
            if self.unverified is not None and not self.unverified_cleared:
                self.unverified_cleared = True
                _forget_unverified(*self.unverified)
        else:
            # A reply whose only reason to check is its save notice draws on the notice's own pool of checks.
            notice = self.notice_without_names is not None and not self.receipt and self.read_reservation is None
            if self.committed_save and self.save_release_deadline is None:
                self.save_release_deadline = write_intake_access.save_release_deadline()
            with write_intake_access.receipt_issuer_binding(self.read_reservation):
                state = write_intake_access.release_state(
                    principal, notice=notice, save_deadline=self.save_release_deadline)
            if self.counts and state is auth_sessions.OriginLogin.UNREADABLE:
                raise _ReceiptCountsUnavailable
            if self.lists_receipts and state is auth_sessions.OriginLogin.UNREADABLE:
                # The check ran out of time: nothing shows that the login changed, so the read may be sent again.
                raise status_unavailable()
            if state is not auth_sessions.OriginLogin.VALID:
                if self.receipt:
                    from .governance.authorization_request import AuthorizationContextUnavailable

                    raise AuthorizationContextUnavailable
                return False
        from . import request_budget

        request_budget.checkpoint()
        return True


_RECEIPT_DELIVERY: contextvars.ContextVar[ReceiptDelivery | None] = contextvars.ContextVar(
    "exomem_intake_delivery", default=None,
)


@contextmanager
def receipt_delivery(
    *, verified_reference_started: float | None = None, reference_renderer: Callable[[Any], Any] | None = None,
    defer_diagnostics: bool = False, managed_receipts: bool = False, source_mode: SourceIntakeMode = "off",
) -> Iterator[ReceiptDelivery]:
    delivery = ReceiptDelivery(
        reference_started=verified_reference_started, reference_renderer=reference_renderer,
        defer_diagnostics=defer_diagnostics, managed_receipts=managed_receipts, source_mode=source_mode,
    )
    token = _RECEIPT_DELIVERY.set(delivery)
    try:
        yield delivery
    finally:
        _RECEIPT_DELIVERY.reset(token)
        if delivery.read_reservation is not None:
            delivery.read_reservation.close()


def touched(intake_id: str) -> None:
    """Mark that this call resends or settles the save `intake_id`, so its reply's save notice names it in full."""
    delivery = _RECEIPT_DELIVERY.get()
    if delivery is not None:
        delivery.touched.add(intake_id)


def unverified_acceptance() -> bool:
    """Whether this call's reply accepts a save whose login check could not finish, so it may name nothing else."""
    delivery = _RECEIPT_DELIVERY.get()
    return delivery is not None and delivery.unverified is not None


def prepare_reference_result(result: Any) -> Any:
    """Use the transport's ordinary renderer on the command's worker thread."""
    delivery = _RECEIPT_DELIVERY.get()
    if delivery is not None and delivery.reference_renderer is not None:
        return delivery.reference_renderer(result)
    return result


def recall_settled() -> bool:
    """Whether this call's reply is a compact recall that settled its own save notices."""
    delivery = _RECEIPT_DELIVERY.get()
    return delivery is not None and delivery.recall_settled


def preparing_reference() -> bool:
    delivery = _RECEIPT_DELIVERY.get()
    return delivery is not None and delivery.reference_started is not None


def receipt_diagnostics_deferred() -> bool:
    """Whether this signed receipt delivers independently of diagnostics."""
    delivery = _RECEIPT_DELIVERY.get()
    return delivery is not None and (delivery.defer_diagnostics or delivery.read_reservation is not None)


#: A reply names at most this many unsettled saves; its totals still count every one.
_UNSETTLED_LIMIT = 5
#: The block's own note of what `user_summary` takes from it; `render_unsettled_writes` removes it
#: from every reply.
_SPOKEN = "spoken_summary"
#: `user_summary` takes nothing from it: there, a doubt about earlier saves reads as one about the
#: save in the reply.
_UNKNOWN_UNSETTLED: dict[str, Any] = {
    "state": "unknown",
    "summary": ("Evermatter could not check your earlier saves just now. "
                "This says nothing about a save in this reply."),
    _SPOKEN: "",
}


def _plural(count: int, one: str, many: str) -> str:
    return one if count == 1 else many


def _listed_tool(command: str) -> str:
    """The tools that the serving surface lists for a command, never the internal command name.

    A row keeps its command, not its operation, and a command can reach the person through several tools (a
    relation decision and an entity creation share one). Naming only the first would label a creation with the
    tool of the decision, so every carrier is named, as `capabilities.active_tools_text` does for prose.
    """
    from . import capabilities

    return capabilities.active_tools_text(command, "write")


_LATER_SAVE_CHECK = (
    "Check the target against the person's latest requested result. A correction can change the failed save's values. "
    "Send only what is missing from the requested result."
)


def review_route() -> str:
    """The call, spelled for the serving surface, that lists every queued save with the reason it failed."""
    from . import capabilities

    return capabilities.active_call_text("review_memory", {"mode": MODE})


def _later_save_next_step(count: int) -> str:
    """The one next step a failure that a later save of its target answered gives; the save notice's
    named line for the failure carries the same step."""
    return (f"Read what {_plural(count, 'it', 'each one')} carried with {review_route()} and its ref. "
            f"{_LATER_SAVE_CHECK}")


#: What a compact recall words its block from (`UnsettledFacts`), removed from every reply like `_SPOKEN`.
_FACTS = "facts"


@dataclass(frozen=True, slots=True)
class UnsettledFacts:
    """What one caller's `unsettled_writes` block is worded from, for a reply that words it shorter."""

    #: What `_unsettled_sentence` takes of the block's counts and names.
    wording: Mapping[str, Any]
    #: The saves that are not past their naming window, and the ones that the block only counts.
    current: int
    past: int
    cloud: bool
    #: Whether the block's own summary offers the shared dismissal.
    offers: bool
    #: Whether saves over seven days old are left out of every count.
    retired: bool
    #: Why each listed save was refused, by reference; empty for a caller who may not read stored details.
    refusals: Mapping[str, str]
    #: The listed saves that landed and whose follow-up failed.
    landed: frozenset[str]


_KEPT_CHECK = ("A later save to the same place may already include this input. "
               "Compare the two before you send it again.")


def _unsettled_sentence(names: Sequence[str], own: int, can_gather: bool = False,
                        kept_names: Sequence[str] = (), kept: int = 0, *, cloud: bool = False,
                        later_names: Sequence[str] = (), later: int = 0, past: int = 0,
                        for_person: bool = False, unnamed: int = 0,
                        refused_names: Sequence[str] = (), refused: int = 0) -> str:
    """What the reply says about the caller's own saves; failed saves it cannot act on are in the diagnostics.

    `own` counts the saves whose outcome is open: they wait, nobody knows whether they landed, or they landed and a
    later step failed. `refused` counts the failed saves that are known not to be saved.
    `past` counts failed and kept saves whose naming window has ended: the sentence counts them and names the review
    that lists them, with no title or reference. Only when it counts nothing else does it say when to tell the person.
    `for_person` leaves out the instructions to the agent. With no names a sentence counts its saves, and `unnamed`
    says how many of them the reply leaves unnamed.
    """
    sentences = []
    if cloud:
        # A chat client gets one neutral sentence for both.
        names, own, refused = [*refused_names, *names], own + refused, 0
    if refused:
        listed = f": {', '.join(refused_names)}" if refused_names else ""
        if refused_names and refused > len(refused_names):
            listed += f" and {refused - len(refused_names)} more"
        sentences.append(
            f"{refused} earlier {_plural(refused, 'save', 'saves')} failed and {_plural(refused, 'is', 'are')} "
            f"not saved{listed}."
        )
    if own:
        # An older save outside the index is counted but not named.
        listed = f": {', '.join(names)}" if names else ""
        if names and own > len(names):
            listed += f" and {own - len(names)} more"
        if cloud:
            sentences.append(f"{own} earlier {_plural(own, 'save needs', 'saves need')} attention{listed}.")
        else:
            route = review_route()
            sentences.append(
                f"{own} {_plural(own, 'save', 'saves')} from earlier {_plural(own, 'is', 'are')} not confirmed{listed}. "
                f"Check {_plural(own, 'it', 'them')} with {route} before you tell the user "
                f"{_plural(own, 'it is', 'they are')} saved."
            )
    if later:
        listed = f": {', '.join(later_names)}" if later_names else ""
        if later_names and later > len(later_names):
            listed += f" and {later - len(later_names)} more"
        sentences.append(
            f"{later} earlier {_plural(later, 'save', 'saves')} failed, and a later save wrote the same target"
            f"{listed}. {_later_save_next_step(later)}"
        )
    if kept:
        listed = ", ".join(kept_names)
        if kept_names and kept > len(kept_names):
            listed += f" and {kept - len(kept_names)} more"
        led = f"Not saved earlier: {listed}." if kept_names else (
            f"{kept} earlier {_plural(kept, 'save is', 'saves are')} not saved.")
        sentences.append(f"{led} The input is kept.")
        if not for_person:
            sentences.append(_KEPT_CHECK)
            it = _plural(kept, "it", "them")
            sentences.append(f"If you sent {it}, tell the person. Otherwise leave {it} out of an answer about "
                             "something else.")
    if unnamed:
        sentences.append(f"This reply does not name {unnamed} of these.")
    if past:
        from . import write_intake_notice

        only_past = "" if own or refused or later or kept else f" {write_intake_notice.PAST_IS_NOT_NEWS}"
        sentences.append(f"{past} earlier {_plural(past, 'save', 'saves')} failed; {review_route()} lists "
                         f"{_plural(past, 'it', 'them')}.{only_past}")
    if can_gather and not cloud:
        from .write_intake_settle import DISMISSAL_GATHER

        sentences.append(DISMISSAL_GATHER)
    return " ".join(sentences)


#: The owner's list of every login's saves on a local service's host, which a reply or the settings may name.
LOCAL_LIST = "evermatter intake list"
#: Where a login checks a save that its list leaves out because the save came before an access renewal.
OLDER_SAVES = "Check an older save by its receipt reference."


def _kept_past_grace() -> tuple[str, str]:
    """The source and condition of a scope's kept saves past their grace that no later edit superseded."""
    from .write_intake_kept import KEPT

    # A literal state, not a parameter: SQLite uses the partial kept-grace index only for its own predicate.
    return ("FROM intake INDEXED BY intake_kept_grace",
            f"WHERE intake.scope = ? AND intake.state = '{KEPT}' AND intake.superseded_at IS NULL "
            "AND COALESCE(intake.told_at, 0) <= ?")


@dataclass(frozen=True)
class FailedSaves:
    """One caller's failed saves, sorted the one way that the reply block and `memory_settings` both state."""

    #: Failed under the caller's current scopes: the queued-write list counts these.
    listed: int
    #: Failed under this login's older access identifiers, which the issuer matched to it; its list leaves them out.
    older: int
    #: Failed under an older access identifier of the caller's client that no login is matched to yet.
    unmatched: int
    #: Every other login's failed saves, and its kept saves past their grace.
    others: int
    #: False when the caller's list may leave out its saves under an older access identifier.
    complete: bool
    #: Per caller scope, in order: its kept saves past their grace, retired ones included.
    kept: tuple[int, ...]
    #: Those of `others` that another sign-in of the caller's client sent and the caller's list shows.
    others_listed: int = 0

    @property
    def own(self) -> int:
        return self.listed + self.older


def failed_saves(conn: sqlite3.Connection, scopes: tuple[str, ...], told_before: float) -> FailedSaves:
    """Split the store's failed saves, and its kept saves past their grace, by whose they are to the caller.

    Reads count rows and the capped open kept rows only; the store must hold its scope index.
    """
    from .write_intake_kept import KEPT

    kept_source, kept_where = _kept_past_grace()
    listed, kept = 0, []
    for scope in scopes:
        listed += conn.execute(
            "SELECT COALESCE(SUM(n), 0) FROM intake_receipt_counts WHERE scope = ? AND state = ?", (scope, FAILED),
        ).fetchone()[0]
        # Stores without the kept schema have no kept receipts, and no kept-grace index to read.
        holds_kept = conn.execute(
            "SELECT 1 FROM intake_receipt_counts WHERE scope = ? AND state = ? AND n > 0", (scope, KEPT),
        ).fetchone()
        kept.append(0 if holds_kept is None else conn.execute(
            f"SELECT COUNT(*) {kept_source} {kept_where}", (scope, told_before),
        ).fetchone()[0])
    all_failed = conn.execute(
        "SELECT COALESCE(SUM(n), 0) FROM intake_receipt_counts WHERE state = ?", (FAILED,),
    ).fetchone()[0]
    # Another login's kept save past its grace waits on a sender who may never return, so it counts with the
    # failed ones. The partial index holds only open kept rows, which the cell cap bounds.
    all_kept = 0
    if conn.execute("SELECT 1 FROM intake_receipt_counts WHERE state = ? AND n > 0", (KEPT,)).fetchone():
        all_kept = conn.execute(
            f"SELECT COUNT(*) {kept_source} WHERE state = '{KEPT}' AND superseded_at IS NULL "
            "AND COALESCE(told_at, 0) <= ?", (told_before,),
        ).fetchone()[0]
    # Failures under this login's older access identifiers are its own once the issuer verified them;
    # unresolved ones are neither its own nor another login's, and the coverage says so.
    complete = write_intake_access.complete_coverage(conn, scopes)
    older, unmatched = (0, 0) if complete else write_intake_access.older_failed_counts(conn, scopes)
    others = max(0, all_failed - listed - older - unmatched) + max(0, all_kept - sum(kept))
    return FailedSaves(listed, older, unmatched, others, complete, tuple(kept))


def _warn_unsettled_unread(error: Exception, elapsed: float) -> None:
    """Say why replies call the earlier saves unknown: the error's type and the time spent.

    Never the error's text, which can hold a path or a title.
    """
    global _unsettled_warned_at
    with _unsettled_warning_lock:
        now = time.monotonic()
        if (_unsettled_warned_at is not None
                and now - _unsettled_warned_at < _UNSETTLED_WARNING_SECONDS):
            return
        _unsettled_warned_at = now
    log.warning("event=unsettled_saves outcome=unread error=%s elapsed_ms=%d", type(error).__name__,
                round(elapsed * 1000))


def _pending_unsettled(vault_root: Path, scopes: tuple[str, ...]) -> dict[str, Any] | None:
    """The caller's `unsettled_writes` block, read from current state before the final release check.

    Reading consumes nothing: a save leaves the block only when it is applied, or failed and
    dismissed. A kept row joins it once the grace after the reply that named it ends, and leaves
    it when it is redeemed, superseded or dismissed. A failed or kept save that the save notice
    retires (`write_intake_notice.retirement`) stays out of the block's saves, counts and summary;
    its row stays.
    """
    from . import write_intake_kept, write_intake_notice
    from .write_intake_kept import GRACE_SECONDS, KEPT, fill_sentence, redeem_call
    from .write_intake_settle import NOT_LANDED_CODE, input_not_kept, unknown_step

    drainer = drainer_for(vault_root)
    revision = drainer.unsettled_revision() if drainer is not None else 0
    if revision is None:
        return None
    from .governance.principal import effective_principal

    details = _stored_details_admitted(vault_root, effective_principal())
    cloud = cloud_cell.cloud_mode_enabled()
    queued_before = time.time() - intake_wait_seconds()
    told_before = time.time() - GRACE_SECONDS
    started = time.monotonic()
    try:
        deadline = started + _UNSETTLED_READ_SECONDS
        with _store(vault_root, mode="read", deadline=deadline) as conn:
            _limit_sqlite_work(conn, deadline)
            conn.execute("BEGIN")
            if not write_intake_access.indexed(conn):
                # Nothing else asks for the index until a save queues, so every reply until then would say unknown.
                if drainer is not None:
                    drainer.mark_scope_index_needed()
                return dict(_UNKNOWN_UNSETTLED)
            any_unsettled = conn.execute(
                "SELECT 1 FROM intake_receipt_counts WHERE state IN (?, ?, ?, ?) AND n > 0 LIMIT 1",
                (*_OPEN_STATES, FAILED, KEPT),
            ).fetchone()
            if any_unsettled is None:
                if drainer is not None:
                    drainer.note_settled(revision)
                return None
            # Titles come from their own bounded table: a reply never opens a save's stored arguments.
            titled = details and _has_table(conn, "intake_titles")
            # A failed row that the owner settled as not landed names how to send it again. A
            # row keeps its digest with its arguments, so the block reads no stored arguments. A
            # store from the previous release has no kept columns until a save writes to it.
            # An unmarked unknown save, which an earlier release left, reads as read-first (decision 3).
            kept_columns = ("intake.argument_digest IS NOT NULL AS holds, "
                            "intake.target_item IS NOT NULL AS targeted, intake.kept_custody AS custody, "
                            + write_intake_kept.unknown_columns(conn)
                            if write_intake_kept.ready(conn)
                            else "0 AS holds, 0 AS targeted, 0 AS custody, 1 AS read_first, ")
            # A failed save that a later save of its target answered (`write_intake_kept.settle_resend`).
            answered = conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?",
                                    (write_intake_kept.LATER_COUNTS,)).fetchone() is not None
            kept_columns += "intake.later_save_at IS NOT NULL AS later, " if answered else "0 AS later, "
            # Why a save was refused is stored display text, as its title is.
            reasons = write_intake_notice.REFUSAL_COLUMNS if details else ", NULL AS message, NULL AS remediation"
            columns = ("intake.id, intake.command, intake.state, intake.seq, "
                       f"intake.error_code, {kept_columns} intake.commit_reached, "
                       f"{write_intake_access.unresolved_effect_sql('intake')} AS unresolved, "
                       f"{write_intake_kept.unwritten_failure_sql('intake')} AS unwritten, "
                       f"{'title_row.title' if titled else 'NULL'} AS title{reasons}")
            titles = " LEFT JOIN intake_titles AS title_row USING (seq)" if titled else ""
            split = failed_saves(conn, scopes, told_before)
            complete = split.complete
            # The registration's age read runs only for a caller whose own scopes hold a save it could leave out.
            own_holds = conn.execute(
                f"SELECT 1 FROM intake_receipt_counts WHERE scope IN ({', '.join('?' for _scope in scopes)}) "
                "AND state IN (?, ?) AND n > 0 LIMIT 1", (*scopes, FAILED, KEPT),
            ).fetchone() is not None
            # The notice's own rule, so both leave out the same saves. An older access identifier's failures are
            # counted, never read by row, so a login that holds a receipt under one retires none: its count would mix
            # every age. Its window still decides the names, and what is older than the window counts as past it.
            retire = (write_intake_notice.retirement(conn, scopes, time.time()) if own_holds
                      else write_intake_notice.Retirement.none(time.time()))
            failed_rows, queued_rows, kept_rows = [], [], []
            kept_source, kept_where = _kept_past_grace()
            own_queued, own_kept, own_later = 0, 0, 0
            # The caller's counted saves whose naming window has ended, which the rows below leave out, and
            # whether one of them can be dismissed with others.
            past_failed, past_later, past_kept, gather_past = split.older, 0, 0, False
            # The caller's retired failed saves, those of them a later save answered, and its retired kept saves.
            retired_failed, retired_later, retired_kept = 0, 0, 0
            for scope, scope_kept in zip(scopes, split.kept, strict=True):
                announced, since = retire.announced(scope) if complete else ("", ())
                # The counts below cover every announced save; the rows name only those inside their window.
                windowed, in_window = retire.named(scope)
                if (aged := retire.scopes.get(scope)) is not None:
                    if complete:
                        retired_failed += aged.failed
                        retired_later += aged.later
                        retired_kept += aged.kept
                    else:
                        past_failed += aged.failed
                        past_later += aged.later
                        past_kept += aged.kept
                        gather_past = gather_past or aged.gather_retired
                    past_failed += aged.past_failed
                    past_later += aged.past_later
                    past_kept += aged.past_kept
                    gather_past = gather_past or aged.gather
                failed_rows += conn.execute(
                    f"SELECT {columns} FROM intake_scoped_receipts AS scope_row INDEXED BY intake_receipt_scope "
                    f"JOIN intake USING (seq){titles} WHERE scope_row.receipt_scope = ? AND scope_row.state = ?"
                    f"{windowed} ORDER BY scope_row.seq DESC LIMIT ?", (scope, FAILED, *in_window, _UNSETTLED_LIMIT),
                ).fetchall()
                # Literal states, not parameters: SQLite uses the partial open-age index only for its own predicate.
                queued_rows += conn.execute(
                    f"SELECT {columns} FROM intake_scoped_receipts AS scope_row JOIN intake USING (seq){titles} "
                    "WHERE scope_row.receipt_scope = ? AND scope_row.state IN ('queued', 'applying') "
                    "AND scope_row.accepted_at <= ? ORDER BY scope_row.accepted_at LIMIT ?",
                    (scope, queued_before, _UNSETTLED_LIMIT),
                ).fetchall()
                if answered:
                    own_later += conn.execute(
                        f"SELECT COALESCE(SUM(n), 0) FROM {write_intake_kept.LATER_COUNTS} WHERE scope = ?", (scope,),
                    ).fetchone()[0]
                # The counts table gives the open total; only saves still inside the wait are counted row by
                # row, so the read never grows with an old backlog.
                open_total = conn.execute(
                    "SELECT COALESCE(SUM(n), 0) FROM intake_receipt_counts WHERE scope = ? AND state IN (?, ?)",
                    (scope, *_OPEN_STATES),
                ).fetchone()[0]
                waiting = conn.execute(
                    "SELECT COUNT(*) FROM intake_scoped_receipts INDEXED BY intake_receipt_open_age "
                    "WHERE receipt_scope = ? AND state IN ('queued', 'applying') AND accepted_at > ?",
                    (scope, queued_before),
                ).fetchone()[0]
                own_queued += max(0, open_total - waiting)
                if scope_kept:
                    # Custody records the same owner scope as the receipt projection. Use the
                    # active index so both reads visit only the scope's capped open kept rows.
                    kept_rows += conn.execute(
                        f"SELECT {columns}, intake.redeem_fill, intake.file_states, "
                        f"{write_intake_kept.overrides_not_kept_sql('intake')} AS overrides_not_kept "
                        f"{kept_source}{titles} {kept_where}{windowed} "
                        "ORDER BY intake.seq DESC LIMIT ?",
                        (scope, told_before, *in_window, _UNSETTLED_LIMIT),
                    ).fetchall()
                    own_kept += scope_kept if not announced else conn.execute(
                        f"SELECT COUNT(*) {kept_source} {kept_where}{announced}", (scope, told_before, *since),
                    ).fetchone()[0]
    except FileNotFoundError:
        return None
    except Exception as error:  # noqa: BLE001 - an unreadable intake shows as unknown, never fails
        _warn_unsettled_unread(error, time.monotonic() - started)
        log.debug("write intake could not read unsettled saves for a reply", exc_info=True)
        return dict(_UNKNOWN_UNSETTLED)
    # One split for this block and the settings (`failed_saves`); a retired failure leaves only the block's own count.
    others, older_own, older_unresolved = split.others, split.older, split.unmatched
    own_failed = max(0, split.own - retired_failed)
    own_later = max(0, own_later - retired_later)
    retired = retired_failed + retired_kept
    own = own_failed + own_queued
    # What the lead sentence names: the saves still inside their window, the unconfirmed and the queued. The past
    # ones stay in `own_failed`, `own_kept` and `truncated`, so a counted failure is never dropped or shown as 0.
    named_own = max(0, own_failed - past_failed) + own_queued
    named_later = max(0, own_later - past_later)
    named_kept = max(0, own_kept - past_kept)
    past = min(past_failed, own_failed) + min(past_kept, own_kept)
    if not own and not own_kept and not others and not older_unresolved:
        return None
    # Failed saves, newest first, then kept saves, newest first, then the saves that have waited
    # longest.
    rows = (sorted(failed_rows, key=lambda row: -row["seq"])
            + sorted(kept_rows, key=lambda row: -row["seq"])
            + sorted(queued_rows, key=lambda row: row["seq"]))
    from . import write_intake_pins
    from .write_intake_settle import shared_dismissal_allowed

    saves, refusals, landed, unwritten = [], {}, set(), set()
    # A counted save past its window offers the dismissal too: its reply has no name to offer it by.
    can_gather = gather_past
    for row in rows[:_UNSETTLED_LIMIT]:
        can_gather |= row["state"] in (FAILED, KEPT) and shared_dismissal_allowed(
            row["error_code"], row["commit_reached"],
        )
        save = {"ref": ref_for(row["id"]), "state": row["state"],
                **({"title": row["title"]} if isinstance(row["title"], str) and row["title"].strip()
                   else {"command": _listed_tool(row["command"])})}
        if row["later"]:
            save["later_save"] = True
        if row["error_code"] == INCOMPLETE_SAVE:
            save["incomplete"] = True  # what it stored is in the memory, without a part of it or without its reply
        if row["unwritten"]:
            unwritten.add(save["ref"])
        if row["state"] == KEPT:
            attach_again = write_intake_pins.names_to_attach(write_intake_pins.states(row["file_states"]))
            if attach_again:
                if details:
                    save["attach_again"] = list(attach_again)
            else:
                save["redeem"] = redeem_call(save["ref"], row["redeem_fill"])
                if row["redeem_fill"]:
                    save["fill"] = fill_sentence(row["redeem_fill"])
                save.update(write_intake_kept.overrides_not_kept(row["overrides_not_kept"]))
        elif row["unresolved"]:
            # Every cell gives the same step, picked by the stored mark; no stored arguments are read (decision 7).
            save["committed"] = None
            save["next_step"] = unknown_step(row["title"], read_first=bool(row["read_first"]))
        elif row["error_code"] == NOT_LANDED_CODE or (
            cloud and row["state"] == FAILED and row["custody"] and not row["commit_reached"]
            and row["error_code"] != write_intake_access.CONFIRMED_CLEANUP
        ):
            if cloud:
                save["committed"] = False
            if row["holds"]:
                save["redeem"] = redeem_call(save["ref"])
            else:
                save["resend"] = input_not_kept(bool(row["targeted"]))
        if row["error_code"] == write_intake_access.CONFIRMED_CLEANUP:
            landed.add(save["ref"])
        elif row["state"] in (FAILED, KEPT) and not row["unresolved"] and row["error_code"] != NOT_LANDED_CODE:
            if refusal := write_intake_notice.refusal_text(row["message"], row["remediation"]):
                refusals[save["ref"]] = refusal
        saves.append(save)
    names = {save["ref"]: save.get("title") or f"untitled ({save['command']})" for save in saves}
    # The later-save sentence asks the agent to read the failed save's content, which only a reader of stored
    # details on a local service can do; any other reader keeps the plain sentences.
    later = named_later if details and not cloud else 0
    # Only a failure that proves that nothing was stored is called not saved. Each other one, and each that is only
    # counted here, is not confirmed: to call a stored save lost makes a person save it twice.
    known_lost = {save["ref"] for save in saves if save["ref"] in unwritten and not (later and save.get("later_save"))}
    refused = len(known_lost)
    wording = dict(
        names=[names[save["ref"]] for save in saves if save["state"] != KEPT and save["ref"] not in known_lost
               and not (later and save.get("later_save"))],
        own=named_own - later - refused,
        refused_names=[names[save["ref"]] for save in saves if save["ref"] in known_lost], refused=refused,
        kept_names=[names[save["ref"]] for save in saves if save["state"] == KEPT], kept=named_kept, cloud=cloud,
        later_names=[names[save["ref"]] for save in saves if save.get("later_save")], later=later,
    )
    summary = _unsettled_sentence(**wording, can_gather=can_gather, past=past)
    # An agent repeats the reply's `user_summary` as it stands, so that takes only the saves that are not past their
    # window: no count of the older ones and no note of the retired ones. How to redeem a save or prepare a dismissal
    # is for the agent, so it stays in the block's own summary.
    spoken = _unsettled_sentence(**wording, for_person=True)
    if summary and retired:
        # Beside what it announces only: a block of old saves alone is silent about them, as the notice is.
        summary += " " + write_intake_notice.OLDER_IN_REVIEW
    block: dict[str, Any] = {
        "state": "ready",
        **({"summary": summary} if summary else {}),
        _SPOKEN: spoken,
        _FACTS: UnsettledFacts(wording=wording, current=named_own + named_kept, past=past, cloud=cloud,
                               offers=can_gather and not cloud, retired=retired > 0, refusals=refusals,
                               landed=frozenset(landed)),
        "saves": saves,
        "queued": own_queued,
        "failed": own_failed,
        "truncated": own + own_kept > len(saves),
        **_coverage(complete),
    }
    if own_kept:
        block["kept"] = own_kept
    # A chat client cannot act on another login's failed save or on one that no login owns yet: the counts and the
    # owner's local list are for the operator, so they stay out of the sentence that the agent repeats.
    diagnostics = {
        **({"other_logins_failed": others} if others else {}),
        **({"unmatched_failed": older_unresolved} if older_unresolved else {}),
        # An older own failure is counted but not named, and a retired one neither; the owner's local list names both.
        **({"next_step": LOCAL_LIST}
           if not cloud and (others or older_unresolved or older_own or retired) else {}),
        # The person's own way to remove a failed save; each save's `ref` is in `saves`.
        **({"dismiss_command": "evermatter intake dismiss <ref>"} if own_failed and not cloud else {}),
    }
    if diagnostics:
        block["diagnostics"] = diagnostics
    return block


def _unsettled_scopes(who: RequestPrincipal | None) -> tuple[str, ...] | None:
    """The caller scopes that own an `unsettled_writes` block; a delegated session has none."""
    if who is None or who.verified_authorization_session is not None:
        return None
    record = principal_record(who)
    return write_intake_access.scopes(record) or None if record is not None else None


def _carries_unsettled(result: Any) -> bool:
    return (isinstance(result, Mapping) and result.get("success") is not False
            and not isinstance(result.get("error"), Mapping) and result.get("replayed") is not True)


def with_unsettled_writes(
    vault_root: Path, result: Any, *, scopes: tuple[str, ...] | None = None, recall: bool = False,
) -> Any:
    """`result` with the caller's `unsettled_writes` block, for an owner's save or a `recall` reply.

    A replay and a delegated session carry no block. A signed login gets its block from the
    transport after the final login check, so this only marks the reply for it.
    """
    if _REPLAY.get() is not None or not _carries_unsettled(result):
        return result
    from .governance.principal import effective_principal

    who = effective_principal()
    if who is not None and who.verified_authorization_session is not None:
        return result
    if who is not None and who.read_view is not None:
        return result  # The block names saves that the view does not hold.
    scopes = scopes or _unsettled_scopes(who)
    if not scopes:
        return result
    delivery = _RECEIPT_DELIVERY.get()
    if delivery is not None and who is not None and write_intake_access.needs_authoritative_release(who):
        delivery.unsettled = (Path(vault_root), scopes)
        delivery.committed_save = not recall
        return result
    block = _pending_unsettled(Path(vault_root), scopes)
    if block is None:
        return result
    if recall:
        block = for_recall(block)
    if who is not None and block["state"] != "unknown":
        try:
            _check_login(who)
        except _StatusUnavailable:
            block = dict(_UNKNOWN_UNSETTLED)
        except _ReceiptUnavailable:
            return result
    if delivery is not None:
        delivery.unsettled_read = block
    return render_unsettled_writes(block, result)


def recall_spoken(wording: Mapping[str, Any]) -> str:
    """What a recall's `user_summary` says of earlier saves: nothing of a refused save whose input is kept.

    An agent repeats that field as it stands, and any conversation of the registration recalls. Its sender was told
    of the refusal, so the block tells the agent, and the block says who tells the person.
    """
    return _unsettled_sentence(**{**wording, "kept": 0, "kept_names": ()}, for_person=True)


def for_recall(block: dict[str, Any]) -> dict[str, Any]:
    """`block` as a recall reply carries it (`recall_spoken`); an unknown one stays as it is."""
    facts = block.get(_FACTS)
    return block if facts is None else {**block, _SPOKEN: recall_spoken(facts.wording)}


def render_unsettled_writes(block: dict[str, Any] | None, result: Any) -> Any:
    """Add the block after the reply's own outcome; `None` after a failed release check marks it unknown."""
    if not isinstance(result, Mapping):
        return result
    block = dict(_UNKNOWN_UNSETTLED if block is None else block)
    spoken = block.pop(_SPOKEN, block.get("summary"))
    block.pop(_FACTS, None)
    summary = result.get("user_summary")
    rendered = {**result, "unsettled_writes": block}
    if isinstance(summary, str) and summary and spoken:
        rendered["user_summary"] = f"{summary} {spoken}" if summary.endswith(".") else f"{summary}. {spoken}"
    return rendered


# --------------------------------------------------------------------------- reads and owner operations


def _stored_details_admitted(
    root: Path, who: RequestPrincipal | None, *, record: bool = True, is_strict: bool = False,
) -> bool:
    """Stored display text carries no disclosure proof for a restricted login.

    `record` marks the reply's delivery as carrying stored details, so its final login check follows. A caller
    that only decides what it may clear passes False: it puts no stored text in the reply.
    `is_strict` asks the rules of the vault for a caller without a login session too, and answers alike on the store's
    thread and beside it (`no_rule_limits`).
    """
    if not is_strict and (who is None or who.administrative_ingress or who.origin_session is None):
        return True
    from . import state_paths
    from .governance import policy

    with state_paths.outside_resolution_scope(), policy.outside_request_policy_snapshot():
        admitted = (no_rule_limits if is_strict else stored_receipt_details_admitted)(root, who)
    delivery = _RECEIPT_DELIVERY.get()
    if record and admitted and delivery is not None and write_intake_access.needs_authoritative_release(who):
        delivery.stored_details = True
    return admitted


def _registration_reach(who: RequestPrincipal | None, details: bool) -> tuple[str, str] | None:
    """The key range of the client registration whose failed saves the notice names to `who`, or None.

    The notice names every failed save of the caller's registration to an unrestricted direct sign-in that passes the
    stored-details check (`details`), so `review_memory` reads and the review's dismissal reach the same set.
    """
    scopes = _unsettled_scopes(who)
    return write_intake_access.registration_range(scopes[0]) if scopes and details else None


def _policy_without_rules(root: Path) -> Policy | None:
    """The policy of a vault in which no rule closes a page: no entry of the access file closes a path, the policy is empty,
    and no marker of a page that left under a rule stands. None where there is such a rule, or one that cannot be read."""
    from . import access
    from .governance import lifecycle, policy

    exclusions = access.publication_policy_exclusions(root)
    if exclusions is None or exclusions[1] or not lifecycle.receipt_markers_absent(root, request_budget.checkpoint):
        return None
    loaded = policy.load(root)
    return loaded if loaded.empty else None


def no_rule_limits(root: Path, who: RequestPrincipal) -> bool:
    """Whether nothing keeps any page of the vault from `who`: no rule of the vault, and no limit of its own.

    The same answer with and without a bound writer, so a write on the store's thread may close what a read beside it shows.
    The collections of the store are not asked: under an empty policy the store withholds a page of a collection from such an
    owner only for the state of that page or of the store, as when the file is not what the rows render to. That limits no reader.
    """
    from .governance import egress

    return _policy_without_rules(root) is not None and egress.unrestricted_content_access(root, who)


def stored_receipt_details_admitted(root: Path, who: RequestPrincipal) -> bool:
    """Opaque stored details need a current unrestricted disclosure basis."""
    from .governance import egress

    loaded = _policy_without_rules(root)
    if loaded is None:
        return False
    # The writer-free answer ignores collection routing, which an owner's file-mode vault keeps after its
    # collections move to the store; the whole-vault gate adds the store-mode case, where the service binds a writer.
    return ((egress.policy_empty_without_writer(root, loaded)
             or egress.whole_vault_policy_empty(root, loaded, principal=who))
            and egress.unrestricted_content_access(root, who))


def _receipt_columns(*, full: bool, details: bool) -> str:
    columns = ("intake.id, intake.seq, intake.principal, intake.command, intake.state, intake.attempts, "
               "intake.accepted_at, intake.error_code, intake.finished_at, intake.commit_reached, "
               f"{write_intake_access.unresolved_effect_sql('intake')} AS unresolved_effect, "
               f"{write_intake_access.queues_again_sql('intake')} AS queues_again, "
               # The cause of a partly stored batch's failure is a refusal code, which a restricted view keeps.
               f"(CASE WHEN intake.error_code = '{INCOMPLETE_SAVE}' AND json_valid(intake.error) "
               "THEN json_extract(intake.error, '$.cause') END) AS incomplete_cause")
    if full:
        # A match is receipt metadata. A restricted exact read keeps it without the stored outcome.
        columns += (f", CASE WHEN intake.state = '{APPLIED}' AND json_valid(intake.outcome) "
                    "THEN json_type(intake.outcome, '$.inferred') = 'true' END AS inferred")
    if details:
        columns += ", intake.error"
        if full:
            columns += ", intake.outcome, intake.arguments"
    return columns


def _applied_result(row: sqlite3.Row) -> dict[str, Any] | None:
    if row["outcome"] is None:
        return None
    outcome = json.loads(row["outcome"])
    if outcome.get("capture_outcome") == "reused":
        # The capture protocol's reused terminal confirms existing custody without a new write.
        outcome["mutated"] = False
    return outcome


def _later_save(conn: sqlite3.Connection, seq: int) -> bool:
    """Whether a later save of its target answered the failed save at `seq` (`write_intake_kept.settle_resend`)."""
    from .write_intake_kept import LATER_COUNTS

    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?",
                    (LATER_COUNTS,)).fetchone() is None:
        return False
    return conn.execute("SELECT 1 FROM intake WHERE seq = ? AND later_save_at IS NOT NULL", (seq,)).fetchone() is not None


def _titles(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row], *, details: bool) -> dict[int, str]:
    """The title that each of `rows` gave its save, for a reader of stored details only.

    A reply past the naming window names no save and points at this list, so the list has to say which save it is.
    """
    if not details or not rows or not _has_table(conn, "intake_titles"):
        return {}
    marks = ", ".join("?" for _ in rows)
    return {seq: title for seq, title in conn.execute(
        f"SELECT seq, title FROM intake_titles WHERE seq IN ({marks})", [row["seq"] for row in rows],
    ) if isinstance(title, str) and title.strip()}


def _later_saves(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row]) -> set[int]:
    """The failed rows among `rows` that a later save of their target answered, in one lookup."""
    from .write_intake_kept import LATER_COUNTS

    sequences = [row["seq"] for row in rows if row["state"] == FAILED]
    if not sequences or conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?",
                                     (LATER_COUNTS,)).fetchone() is None:
        return set()
    marks = ", ".join("?" for _ in sequences)
    return {row[0] for row in conn.execute(
        f"SELECT seq FROM intake WHERE seq IN ({marks}) AND later_save_at IS NOT NULL", sequences)}


def _kept_columns(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row]) -> dict[int, sqlite3.Row]:
    """The kept columns of the rows in a kept state, in one lookup.

    Only a store that holds such a row has them, so a store from the previous release is never
    asked for them.
    """
    from .write_intake_kept import KEPT_STATES, overrides_not_kept_sql

    sequences = [row["seq"] for row in rows if row["state"] in KEPT_STATES]
    if not sequences:
        return {}
    marks = ", ".join("?" for _ in sequences)
    return {kept["seq"]: kept for kept in conn.execute(
        "SELECT seq, attempt_count, superseded_at, redeem_fill, kept_custody, file_states, "
        f"{overrides_not_kept_sql('intake')} AS overrides_not_kept, "
        "argument_digest IS NOT NULL AS holds, arguments IS NOT NULL AS input_kept, "
        "json_extract(outcome, '$.settled_by_resend') AS own_call "
        f"FROM intake WHERE seq IN ({marks})", sequences,
    )}


def _view(
    row: sqlite3.Row, *, full: bool, position: int | None, details: bool = True, local_recovery: bool = False,
    kept: sqlite3.Row | None = None,
) -> dict[str, Any]:
    state = row["state"]
    view: dict[str, Any] = {
        "ref": ref_for(row["id"]),
        "command": row["command"],
        "state": state,
        "status": ACCEPTED if state in _OPEN_STATES else COMMITTED if state == APPLIED else FAILED,
        "attempts": row["attempts"],
        "accepted_at": _iso(row["accepted_at"]),
        "age_seconds": round(time.time() - row["accepted_at"], 1),
    }
    if row["state"] in _OPEN_STATES:
        view["position"] = position
        if row["error_code"]:
            view["last_wait_reason"] = row["error_code"]
        if full and details and row["outcome"] is not None:
            # A partly stored Source batch: the files stored so far, and the ones the service still retries.
            view["outcome"] = json.loads(row["outcome"])
    if row["state"] == FAILED:
        if full and details and row["outcome"] and (left := json.loads(row["outcome"]).get("left_files")):
            view["left_files"] = left  # what a save that did not land left in the vault (`write_intake_sweep._keep_claim`)
        if row["unresolved_effect"]:
            unknown = row["error_code"] == write_intake_access.UNKNOWN_EFFECT
            recorded = json.loads(row["error"]) if details and row["error"] else None
            if row["error_code"] == INCOMPLETE_SAVE:
                # A partly stored batch: earlier passes proved the files they stored, and its own failure names the
                # files whose outcome the last pass left unconfirmed. Its cause is a code, not content, so a login
                # without the details still reads why it ended.
                view["committed"] = True
                view["error"] = recorded if recorded is not None else _restricted_error(row)
            else:
                view["committed"] = None
                view["error"] = (
                    {"code": write_intake_access.UNKNOWN_EFFECT}
                    if unknown and not details else _unproved_replay_effect().as_public_dict()
                )
            if local_recovery and recorded is not None:
                if unknown and "diagnostics" in recorded:
                    view["diagnostics"] = recorded["diagnostics"]
                elif recorded != view["error"]:
                    view["diagnostics"] = {"recorded_refusal": recorded}
        elif details and row["error"]:
            view["error"] = json.loads(row["error"])
        elif row["error_code"] == write_intake_access.CONFIRMED_CLEANUP:
            view["error"] = {"code": write_intake_access.COMMITTED_FAILURE_CODE, "outcome": {"committed": True}}
        else:
            view["error"] = _restricted_error(row)
    if kept is not None:
        # A refused save whose input is kept: the refusal counts its attempts, and its redeem
        # names the override that an edit by a key alone leaves to fill.
        from . import write_intake_kept, write_intake_pins

        view["attempts"] = kept["attempt_count"]
        view["superseded"] = kept["superseded_at"] is not None
        if details and row["error"]:
            view["error"] = json.loads(row["error"])
            # The mark is said once, beside the redeem it concerns.
            view["error"].pop(write_intake_kept.OVERRIDES_NOT_KEPT, None)
        attach_again = write_intake_pins.names_to_attach(write_intake_pins.states(kept["file_states"]))
        if attach_again and details:
            view["attach_again"] = list(attach_again)
        if kept["holds"] and not (
                attach_again or row["unresolved_effect"] or row["error_code"] == write_intake_access.UNKNOWN_EFFECT):
            view["redeem"] = write_intake_kept.redeem_call(view["ref"], kept["redeem_fill"])
            if kept["redeem_fill"]:
                view["fill"] = write_intake_kept.fill_sentence(kept["redeem_fill"])
            view.update(write_intake_kept.overrides_not_kept(kept["overrides_not_kept"]))
        # A failed row can still store its call without offering a redeem; the superseded
        # summary reads this, not the redeem's digest.
        view["input_kept"] = bool(kept["input_kept"])
    if row["state"] == APPLIED:
        view["finished_at"] = _iso(row["finished_at"])
        if full and row["inferred"]:
            view.update(status="uncertain", committed=None)
        if full and details:
            view["outcome"] = _applied_result(row)
    if full and details and row["arguments"] is not None:
        view["arguments"] = json.loads(row["arguments"])
    return view


def _restricted_error(row: sqlite3.Row) -> dict[str, Any]:
    """A failed save's refusal for a login without its details: its code, and the code of a partly stored
    batch's cause, which names no content."""
    cause = row["incomplete_cause"]
    return {"code": row["error_code"], **({"cause": cause} if isinstance(cause, str) else {})}


def _stored_files(outcome: Any) -> tuple[int, int] | None:
    """How many of a Source reply's files are stored, and of how many, when the reply names each file."""
    from .write_intake_inputs import STORED_OUTCOMES

    files = outcome.get("files") if isinstance(outcome, Mapping) else None
    if not isinstance(files, list) or not all(isinstance(file, Mapping) for file in files):
        return None
    return sum(1 for file in files if file.get("outcome") in STORED_OUTCOMES), len(files)


def _records_row_lead(outcome: Any) -> str | None:
    """The lead of an applied Records row save, as its own outcome states it, else None.

    The replay ran the save through the same release step as a direct save, so the outcome's
    `user_summary` already names the row and its collection as that caller may read them.
    The receipt shows that outcome only to a caller that reads its details.
    """
    if not isinstance(outcome, Mapping):
        return None
    keys = ("collection_id", "item_key", "user_summary")
    if not all(isinstance(outcome.get(key), str) for key in keys):
        return None
    return outcome["user_summary"] or None


def _summary_line(state_counts: Mapping[str, int], open_kept: int) -> str:
    """The list's headline. A refused save is stored as kept; one that a later save answered (`open_kept` leaves it
    out) is still listed, marked superseded, and is no failure any more."""
    queued = state_counts.get(QUEUED, 0) + state_counts.get(APPLYING, 0)
    return f"{queued} queued save(s) waiting, {state_counts.get(FAILED, 0) + open_kept} failed save(s) to review."


def _open_kept(conn: sqlite3.Connection, scopes: write_intake_access.Scopes, told_before: float | None = None) -> int:
    """The refused saves of `scopes`, or of every scope for None, that no later save answered.

    With `told_before`, only the ones past their grace, as a reply's count of another login's saves reads them. Call
    it only for a store that holds a kept row: an older store has no kept columns. The kept cap bounds the rows read.
    """
    from .write_intake_kept import KEPT

    held = "" if scopes is None else f" AND scope IN ({', '.join('?' for _scope in scopes)})"
    grace = "" if told_before is None else " AND COALESCE(told_at, 0) <= ?"
    # A literal state: SQLite uses the partial kept-grace index only for its own predicate.
    return conn.execute(
        f"SELECT COUNT(*) FROM intake INDEXED BY intake_kept_grace WHERE state = '{KEPT}' "
        f"AND superseded_at IS NULL{held}{grace}",
        (*(scopes or ()), *(() if told_before is None else (told_before,))),
    ).fetchone()[0]


def declaration_mark(vault_root: Path, *, seconds: float, guard_sensitive: bool = False) -> int | None:
    """The lowest `seq` that a save open now, or accepted from now on, holds; None where that is unknown.

    A check that reads a declaration takes this mark before that read and, only once the read refuses, asks
    `declaration_changed_since`. A save that has ended reopens only under a new `seq` above every assigned one
    (`_requeue_at_tail`), AUTOINCREMENT never reuses a `seq`, and an ended save stays a row until retention or
    dismissal removes it. So a change that commits between the two
    reads comes from a save that was open at the mark or was accepted after it, each at or above the mark.

    The mark is the first open save's `seq`, else one more than the last assigned `seq`. SQLite keeps that
    number even when the save is deleted. The lowest `seq` of each open state is a seek on `intake_state`.
    A refusal that depends on current row guards gives up when any save is open. Its replay can change a guard.
    """
    row = _declaration_query(
        vault_root, seconds,
        "SELECT COALESCE((SELECT seq FROM sqlite_sequence WHERE name = 'intake'), 0), "
        "(SELECT MIN(seq) FROM intake WHERE state = ?), (SELECT MIN(seq) FROM intake WHERE state = ?)",
        _OPEN_STATES, empty=(0, None, None),
    )
    if row is None:
        return None
    last, *first_open = row
    marker = min((int(seq) for seq in first_open if seq is not None), default=int(last) + 1)
    return None if guard_sensitive and marker <= last else marker


def page_created_since(
    vault_root: Path, marker: int, *, seconds: float, name: str | None = None,
) -> bool | None:
    """Whether a save at or after `marker`, in whatever state it is now, may have made a page appear; None where unknown.

    `marker` is `declaration_mark`'s. The saves from it to the last one assigned are read, at most
    `_DECLARATION_SCAN_ROWS`, and one counts unless its command declares `creates_no_page`. A missing `seq` in
    that run is a save that was withdrawn, pruned or moved, so the answer is unknown, as for
    `declaration_pages_changed_since`.

    A caller that looks for one page by a bare `name`, a title or a file name with no folder, passes it. A save
    whose command titles its page by its own argument (`operation_entries.titles_the_page_it_creates`) no longer
    counts when neither that title nor the file name it gives the page can be `name` (`page_names.may_answer_to`).
    A save that has ended keeps no arguments, so it counts.
    """
    from . import operation_entries, page_names

    rows = _declaration_query(
        vault_root, seconds,
        "SELECT COALESCE((SELECT seq FROM sqlite_sequence WHERE name = 'intake'), 0), i.seq, i.command, "
        "json_extract(i.arguments, '$.title'), json_extract(i.arguments, '$.slug') "
        "FROM (SELECT 1) LEFT JOIN intake i ON i.seq >= ? ORDER BY i.seq LIMIT ?",
        (marker, _DECLARATION_SCAN_ROWS + 1), empty=(), all_rows=True,
    )
    if rows is None:
        return None
    if not rows:  # no store was ever written, so nothing was accepted
        return False
    last = rows[0][0]
    saves = [tuple(save) for _last, *save in rows if save[0] is not None]
    if len(saves) > _DECLARATION_SCAN_ROWS or [save[0] for save in saves] != list(range(marker, last + 1)):
        return None

    def may_create(saved_by: str, title: Any, slug: Any) -> bool:
        if (command := command_named(saved_by)) is None:
            return True
        if command.creates_no_page:
            return False
        if name is None or not operation_entries.titles_the_page_it_creates(saved_by):
            return True
        given = page_names.given_names(title, slug)
        return given is None or page_names.may_answer_to(given, name)

    return any(may_create(*save) for _seq, *save in saves)


def declaration_changed_since(
    vault_root: Path, marker: int, *, seconds: float, guard_sensitive: bool = False,
) -> bool | None:
    """Whether a save at or after `marker`, in whatever state it is now, may have changed a declaration; None
    where that is unknown. Read the last possible change from one row. A deleted save can still count until
    the first open save moves past it. A store that has not added the marker answers unknown.
    For a refusal that depends on row guards, any acceptance since the mark can change the guard.
    """
    sql = (
        "SELECT COALESCE((SELECT seq FROM sqlite_sequence WHERE name = 'intake'), 0) >= ?"
        if guard_sensitive else "SELECT last_seq >= ? FROM intake_declaration_state WHERE id = 1"
    )
    row = _declaration_query(vault_root, seconds, sql, (marker,), empty=(0,))
    return None if row is None else bool(row[0])


def _declaration_query(
    vault_root: Path, seconds: float, sql: str, parameters: Sequence[Any], *, empty: tuple[Any, ...],
    all_rows: bool = False,
) -> tuple[Any, ...] | None:
    """The one row that `sql` answers within `seconds`, `empty` where no save was ever queued, None where it is
    unknown. The wait to open the store counts: the statement gets only the time that the open left, none at all
    once it is spent, and an answer that arrives later is unknown too."""
    if seconds <= 0:
        return None
    deadline = time.monotonic() + seconds
    try:
        with _store(vault_root, mode="read", deadline=deadline) as conn:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            conn.execute(f"PRAGMA busy_timeout={math.ceil(remaining * 1000)}")
            _limit_sqlite_work(conn, deadline)
            answer = conn.execute(sql, parameters)
            row = tuple(tuple(found) for found in answer.fetchall()) if all_rows else tuple(answer.fetchone())
    except FileNotFoundError:
        row = empty
    except Exception:  # noqa: BLE001 - a queue that cannot be read is an unknown, never an empty one
        log.debug("write intake could not read its queued saves", exc_info=True)
        return None
    return row if time.monotonic() < deadline else None


class _ReceiptUnavailable(OpError):
    """The receipt is missing or this request cannot disclose it."""


def _receipt_unavailable(*, write: bool = False, lookup: bool = False, ref: Any = None) -> _ReceiptUnavailable:
    from . import save_findings

    # Only an exact lookup can race its own save's acceptance, so only it suggests a retry.
    retry = "If the save was sent moments ago, retry shortly. Otherwise check" if lookup else "Check"
    message, fix = save_findings.NOT_HERE if save_findings.names_one(ref) else (
        "this queued save is unavailable",
        f"{retry} the reference. Only the login that sent a save can read it, and signing in again "
        "does not restore access. The local owner can also check it.",
    )
    return _ReceiptUnavailable("QUEUED_WRITE_NOT_FOUND", message, fix, details={"committed": None} if write else None)


@dataclass(frozen=True)
class _Held:
    """A stored answer that refuses the call: it runs nothing and passes the receipt read's own error handling."""

    refusal: Exception


class _HeldDuringAdmission(Exception):
    """Keep a retained save's refusal out of queue failure fallbacks."""

    def __init__(self, refusal: Exception) -> None:
        super().__init__()
        self.refusal = refusal


def _already_sent(*, queued: bool) -> OpError:
    """An identical save of another sign-in is still open: this call runs nothing, and no retry helps."""
    where = "is queued" if queued else "is being applied now"
    error = OpError(
        "SAVE_ALREADY_SENT", f"Already sent: an identical save {where}, so this call did not send it again.",
        "Tell the person it was sent already, and read the target later to see whether it landed.",
        details={"committed": None},
    )
    error.nothing_to_keep = True  # type: ignore[attr-defined]
    return error


def authoritative_reference_request(command: str, arguments: Mapping[str, Any], principal: RequestPrincipal) -> bool:
    """Use strict issuer verification before serving a signed exact receipt lookup."""
    from .save_findings import names_one

    ref = arguments.get("ref")
    return (command == "review_memory" and arguments.get("mode") == MODE
            and (bool(context_refs.parse_ref(ref, NAMESPACE)) or names_one(ref))
            and receipt_eligible(principal) and write_intake_access.needs_authoritative_release(principal))


def authoritative_receipt_read_request(command: str, arguments: Mapping[str, Any], principal: RequestPrincipal) -> bool:
    """Identify signed receipt-list and count requests before tracing can wait."""
    return ((command == "review_memory" and arguments.get("mode") == MODE or command == "coordination_status")
            and receipt_eligible(principal) and write_intake_access.needs_authoritative_release(principal))


def reference_unavailable(started_at: float | None, *, lookup: bool = True, ref: Any = None) -> _ReceiptUnavailable:
    """A padded not-found refusal; `lookup` is False where the reference came from a stored row."""
    _pad_reference_refusal(started_at)
    return _receipt_unavailable(lookup=lookup, ref=ref)


def _unchecked_reference(delivery: ReceiptDelivery | None) -> _StatusUnavailable:
    """Refuse an exact lookup retryably when its login or store check ran out of time."""
    if delivery is not None:
        delivery.unchecked = True
    return status_unavailable()


def _pad_reference_refusal(started_at: float | None) -> None:
    if started_at is None:
        return
    from .governance import projection_timing

    if not projection_timing.defer_refusal_floor(started_at):
        projection_timing.pad_to_refusal_floor(started_at)


class _ScopedRetryUnavailable(OpError):
    """Retained retry evidence could not be proved within the scoped read allowance."""


class _StatusUnavailable(_ReceiptUnavailable):
    """The service could not check the login or the store in time, so the outcome is unknown."""


def refuses_login(error: BaseException) -> bool:
    """Whether `error` refused the caller's login, as not valid or not verifiable now.

    That is an authority refusal, so the seam keeps no input for it. A refusal over the bound of saves stored before
    their login is verified is one too: keeping its input would spend the kept capacity that every login shares.
    """
    return isinstance(error, _ReceiptUnavailable | _UnverifiedCapacityRefusal)


class _ReceiptCountsUnavailable(Exception):
    """The transport must replace unproved signed status with unknown counts."""


def withhold_receipt_counts(result: Any, delivery: ReceiptDelivery | None = None) -> dict[str, Any]:
    """Keep a status reply but report its receipt counts as unknown after a failed release check.

    The login that a `save_notice`'s names would go to is the one the issuer could not confirm, so the
    names go and the count line stays: the notice without names takes its place. A notice that `delivery`
    holds no such copy for named nobody this login needs a check for, so it stays as it is. Without the
    `delivery`, nothing tells a named notice from a nameless one, and the notice goes.
    """
    from . import write_intake_notice

    if not isinstance(result, Mapping):
        return {"write_intake": {"state": "unknown"}}
    kept = {key: value for key, value in result.items() if key != write_intake_notice.NOTICE_KEY}
    if delivery is not None and delivery.reply_without_counts is not None:
        kept.update(delivery.reply_without_counts)
    notice = result.get(write_intake_notice.NOTICE_KEY)
    if notice is not None and delivery is not None:
        if delivery.notice_without_names is not None:
            write_intake_notice.names_withheld(delivery, "receipt_counts_unavailable")
            notice = delivery.notice_without_names
        if notice:
            kept[write_intake_notice.NOTICE_KEY] = notice
    return {**kept, "write_intake": {"state": "unknown"}}


def offer_reply_without_counts(fields: Mapping[str, Any]) -> None:
    """Give the transport the reply's fields without the receipt counts that this request read.

    For a reply that states those counts in its own words, outside a `write_intake` block that
    `withhold_receipt_counts` replaces. Only a read whose counts wait for the final login check needs it.
    """
    delivery = _RECEIPT_DELIVERY.get()
    if delivery is not None and delivery.counts:
        delivery.reply_without_counts = dict(fields)


def status_unavailable(*, write: bool = False, accepted: bool = True) -> _StatusUnavailable:
    """The retryable refusal for a login or store that could not be checked in time."""
    details: dict[str, Any] = {"status": "retryable"}
    if write:
        details["committed"] = None if accepted else False
    return _StatusUnavailable(
        "QUEUED_WRITE_STATUS_UNAVAILABLE", "the service could not verify this login yet",
        "Retry shortly using the same request.", details=details,
    )


def _name_receipt(error: _StatusUnavailable, intake_id: str, title: str | None, ran: bool) -> _StatusUnavailable:
    """Put the receipt that a save already has on the refusal of the login check that followed it.

    The sender wrote that receipt in this request, so it may read its reference again once the login can
    be checked. Only a refusal that the save's own request raises names it, never a lookup or a resend.
    A save that only queued has not run, so it says it is queued. One that may have run says to check its
    target, named by the title that the sender gave: its path would send the agent to a note that exists anyway.
    """
    from . import write_intake_kept

    keeping = write_intake_kept.Keeping(intake_id)
    if ran:
        write_intake_kept.mark(error, keeping, unconfirmed=title or "the change")
    else:
        write_intake_kept.mark(error, keeping, queued=True)
    return error


def _require_login(state: auth_sessions.OriginLogin, *, write: bool, accepted: bool = True, ref: Any = None) -> None:
    """Refuse an invalid login like a missing receipt and an unconfirmed one as retryable."""
    if state is auth_sessions.OriginLogin.VALID:
        return
    if state is auth_sessions.OriginLogin.NOT_VALID:
        raise _receipt_unavailable(write=write, ref=ref)
    raise status_unavailable(write=write, accepted=accepted)


def _admission_state(principal: RequestPrincipal) -> auth_sessions.OriginLogin:
    try:
        return write_intake_access.admission_authority(principal)
    except (OSError, RuntimeError):
        log.warning("write intake could not run admission issuer proof", exc_info=True)
        return auth_sessions.OriginLogin.UNREADABLE


def _check_admission_authority(principal: RequestPrincipal, *, accepted: bool) -> None:
    """The check of a resend or a release: a login whose check could not finish is refused retryably."""
    _require_login(_admission_state(principal), write=True, accepted=accepted)


def _admit_login(principal: RequestPrincipal) -> bool:
    """Admit a new save from this login: True when the issuer verified it, False when its check could not finish.

    A login found not valid is refused. One whose check could not finish is admitted all the same, because the
    drainer verifies it before the replay (`auth_sessions.background_login_state`) and a refusal here drops the save.
    """
    state = _admission_state(principal)
    if state is auth_sessions.OriginLogin.UNREADABLE:
        return False
    _require_login(state, write=True)
    return True


def _forget_unverified(vault_root: Path, login: str) -> None:
    """Clear the marks of a login that the transport's release check verified, within the request's budget."""
    from . import request_budget, write_intake_capacity

    seconds = _FORGET_UNVERIFIED_SECONDS
    if (budget := request_budget.current()) is not None:
        seconds = min(seconds, budget.remaining())
    deadline = time.monotonic() + seconds
    try:
        with _write(vault_root, deadline=deadline, work_deadline=deadline) as conn:
            write_intake_capacity.forget_unverified(conn, login, _OPEN_STATES)
    except Exception:  # noqa: BLE001 - best effort, as below
        # Best effort for a save already stored: no failure here may fail its reply. The marks stay until this
        # login's next verified save clears them; until then they count against its bound.
        log.info("write intake could not clear a verified login's unverified saves", exc_info=True)


def _refuse_unverified_resend(verified: bool) -> None:
    """Answer an existing receipt only to a verified login; any other gets the retryable refusal of a resend."""
    if not verified:
        raise status_unavailable(write=True)


def _check_login(
    principal: RequestPrincipal | None, *, write: bool = False, exact: bool = False, record_delivery: bool = False,
) -> None:
    """Check whether this login can be verified now, and mark the reply for the transport's final check."""
    if principal is None:
        return
    _require_login(write_intake_access.release_state(principal, exact=exact), write=write)
    if record_delivery:
        require_receipt_release(principal)


def require_receipt_release(principal: RequestPrincipal | None) -> None:
    """Make the transport recheck authoritative login after a receipt reply is built."""
    delivery = _RECEIPT_DELIVERY.get()
    if delivery is not None and principal is not None and write_intake_access.needs_authoritative_release(principal):
        delivery.receipt = True


def _release_admission(principal: RequestPrincipal, *, unverified: tuple[Path, str] | None = None) -> None:
    """Mark the reply of a new save for the transport's bounded release check, or run that check now.

    `unverified` names the vault and login key of a save whose admission check could not finish.
    """
    delivery = _RECEIPT_DELIVERY.get()
    if delivery is not None and write_intake_access.needs_authoritative_release(principal):
        delivery.receipt = delivery.admission = True
        delivery.unverified = delivery.unverified or unverified
    elif unverified is None:
        _check_admission_authority(principal, accepted=True)
    # Otherwise the reply names only the save that this call sent, so a check that cannot finish withholds nothing.


class _IntakeCapacityRefusal(OpError):
    """An intake producer could not retain another save."""


class _UnverifiedCapacityRefusal(_IntakeCapacityRefusal):
    """A login whose check could not finish already holds its bound of open saves (`write_intake_capacity`)."""


def _intake_capacity_refusal(*, ready: bool) -> _IntakeCapacityRefusal:
    return _IntakeCapacityRefusal(
        "WRITE_INTAKE_BUSY",
        "the save queue is full" if ready else "the save queue is checking its retained capacity",
        "Retry the same request after the service finishes earlier saves or finishes checking the queue.",
        details={"status": "retryable", "committed": False,
                 "cause": "write_intake_full" if ready else "write_intake_capacity_unavailable"},
    )


#: What an answer says of a save whose claim could not rule out that an earlier send of it landed.
_EARLIER_SEND_UNKNOWN = "it is not known whether an earlier send of this save landed"


def _undenied(full: _IntakeCapacityRefusal) -> _IntakeCapacityRefusal:
    """The refusal of a full queue for a call whose claim may hold the save: it denies nothing, so it keeps no input.

    A kept input is redeemed under a key of its own, long after the claim of a landed save expires, so a redeem
    would write that save twice. The same call sent again is judged by its claim.
    """
    return type(full)(
        # In the message, because a reply that names a retry leaves out the remediation.
        full.code, f"{full.message}; this send saved nothing, no copy of it is kept, and {_EARLIER_SEND_UNKNOWN}",
        f"{str(full.remediation).rstrip('.')}, with the same idempotency key if it carried one.",
        details={**full.details, "committed": None},
    )


def _refused_unrun(error: OpError) -> bool:
    """Whether the boundary or the store was busy and this send committed nothing."""
    return error.code in ACCEPTED_REFUSALS and error.details.get("committed") is False


def _refuse_open_claim() -> Any:
    """Answer as a call's own route does while the claim of its key has no known outcome, and run nothing."""
    raise OpError(
        "MUTATION_ACKNOWLEDGEMENT_PENDING",
        "an identical save was sent before; its commit outcome is not yet known",
        "Send the same save again shortly to learn its outcome.",
        details={"status": "uncertain", "committed": None},
    )


def _scoped_retry_unavailable() -> _ScopedRetryUnavailable:
    return _ScopedRetryUnavailable(
        "QUEUED_WRITE_STATUS_UNAVAILABLE", "the service could not check the earlier save",
        "Check the save by its receipt reference or retry shortly using the same request.",
        details={"status": "retryable", "committed": None},
    )


def _claim_unread() -> _ScopedRetryUnavailable:
    """The refusal of a call that ran nothing and could not learn whether an earlier send of it was saved."""
    return _ScopedRetryUnavailable(
        "QUEUED_WRITE_STATUS_UNAVAILABLE",
        # In the message, because a reply that names a retry leaves out the remediation.
        "this send saved nothing, and the service could not check whether an earlier send of this save landed",
        "Send the same call again shortly, with the same idempotency key if it carried one.",
        details={"status": "retryable", "committed": None},
    )


def _read_scope(principal: RequestPrincipal | None) -> write_intake_access.Scopes:
    # Local intake administration passes no request principal and can recover any receipt.
    if principal is None or principal.administrative_ingress:
        return None
    record = principal_record(principal)
    if record is None or not (scopes := write_intake_access.scopes(record)):
        raise _receipt_unavailable()
    return scopes


@contextmanager
def _receipt_list_reader(
    vault_root: Path, principal: RequestPrincipal | None, *, counts: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Hold one signed receipt reservation through data read and wire delivery."""
    if principal is None or not write_intake_access.needs_authoritative_release(principal):
        with _store(vault_root, mode="read") as conn:
            conn.execute("BEGIN")
            yield conn
        _check_login(principal, record_delivery=True)
        return
    # Counts that go unread are only left out of a status, so a status does not wait for a slow check.
    reserved = write_intake_access.reserve_receipt_reader(principal, patient=not counts)
    if reserved is None:
        raise _scoped_retry_unavailable()
    keep = False
    try:
        missing = None
        with write_intake_access.receipt_issuer_binding(reserved):
            _check_login(principal)
            try:
                with _bounded_receipt_snapshot(vault_root) as conn:
                    yield conn
            except FileNotFoundError as error:
                # An empty result still needs the same proof before release.
                missing = error
            # A list names no single receipt, so an unconfirmed login stays retryable after the read too.
            _check_login(principal)
        delivery = _RECEIPT_DELIVERY.get()
        if delivery is not None:
            delivery.receipt = True
            delivery.read_reservation, delivery.counts = reserved, counts
            keep = True
        if missing is not None:
            raise missing
    finally:
        if not keep:
            reserved.close()


def pending_refs(
    vault_root: Path, refs: list[str], *, principal: RequestPrincipal,
) -> list[dict[str, str]] | None:
    """Explicit status hints at read release, without awaiting or opening proposed content."""
    invalid = OpError("INVALID_PENDING_WRITE_REFS", "pass up to five queued save references from write replies")
    if not isinstance(refs, list) or len(refs) > _PENDING_REFS_CAP:
        raise invalid
    ids = []
    for ref in refs:
        identifier = context_refs.parse_ref(ref, NAMESPACE)
        if identifier is None or len(identifier) != 32 or any(char not in "0123456789abcdef" for char in identifier):
            raise invalid
        ids.append(identifier)
    if not ids:
        return []
    try:
        scopes = _read_scope(principal)
        _check_login(principal, record_delivery=True)
    except _StatusUnavailable:
        # No row was read: an unconfirmed login leaves the status unknown, not empty.
        return None
    except _ReceiptUnavailable:
        return []
    caller = principal_record(principal)
    keys = tuple(dict.fromkeys(ids))
    parameters = ",".join("?" for _ in keys)
    budget = request_budget.current()
    seconds = _PENDING_READ_SECONDS if budget is None else min(_PENDING_READ_SECONDS, budget.remaining())
    deadline = time.monotonic() + seconds
    try:
        with _store(vault_root, mode="read", deadline=deadline) as conn:
            _limit_sqlite_work(conn, deadline)
            conn.execute("BEGIN")
            rows = conn.execute(
                f"SELECT id, principal FROM intake WHERE id IN ({parameters}) AND state IN (?, ?)",  # noqa: S608
                (*keys, *_OPEN_STATES),
            ).fetchall()
            matching = {row["id"] for row in rows if write_intake_access.exact_lookup_matches(conn, row, caller, scopes)}
    except Exception:  # noqa: BLE001 - unreadable intake remains unknown; canonical reads still work
        log.debug("write intake could not release pending references", exc_info=True)
        return None
    if time.monotonic() >= deadline:
        return None
    return [{"ref": ref_for(key), "status": ACCEPTED} for key in keys if key in matching]


def _counts(conn: sqlite3.Connection, scopes: write_intake_access.Scopes) -> dict[str, int]:
    if scopes is None:
        rows = conn.execute("SELECT state, COUNT(*) AS n FROM intake GROUP BY state")
    else:
        if not write_intake_access.indexed(conn):
            raise OpError(
                "QUEUED_WRITE_STATUS_UNAVAILABLE", "the queued save list is unavailable",
                "Check one save by its receipt reference, or use local intake review for older saves.",
            )
        rows = (row for scope in scopes for row in conn.execute(
            "SELECT state, n FROM intake_receipt_counts WHERE scope = ?", (scope,)
        ))
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + row["n"]
    return counts


#: How long the read-only drain count may wait for the intake store; it runs off the result path.
_DRAIN_COUNT_SECONDS = 2.0


def drain_counts(vault_root: Path) -> tuple[int, int] | None:
    """Open saves that the drainer will land, and kept saves that wait for a person; None when unreadable.

    The serving-vault block reports them while the vault serves read-only. A vault whose intake
    was never created holds neither.
    """
    from .write_intake_kept import KEPT_STATES

    states = (*_OPEN_STATES, *KEPT_STATES)
    rows = _declaration_query(
        vault_root, _DRAIN_COUNT_SECONDS,
        f"SELECT state, COUNT(*) FROM intake WHERE state IN ({', '.join('?' for _ in states)}) GROUP BY state",  # noqa: S608
        states, empty=(), all_rows=True,
    )
    if rows is None:
        return None
    counts = {str(state): int(count) for state, count in rows}
    return (
        sum(counts.get(state, 0) for state in _OPEN_STATES),
        sum(counts.get(state, 0) for state in KEPT_STATES),
    )


#: A list continuation names the segment of the last listed save: open in arrival order, or failed newest first.
_OPEN_SEGMENT, _FAILED_SEGMENT = "o", "f"


def _seek_receipts(
    conn: sqlite3.Connection, scopes: write_intake_access.Scopes, states: tuple[str, ...], after: int | None,
    cap: int, *, newest_first: bool, details: bool,
) -> list[sqlite3.Row]:
    selection = f"SELECT {_receipt_columns(full=False, details=details)} FROM intake"
    order, bound = ("DESC", "<") if newest_first else ("ASC", ">")
    after = (math.inf if newest_first else 0) if after is None else after
    if scopes is None:
        marks = ", ".join("?" for _ in states)
        return conn.execute(f"{selection} WHERE state IN ({marks}) AND seq {bound} ? ORDER BY seq {order} LIMIT ?",
                            (*states, after, cap)).fetchall()
    # Each scope and state uses a separate bounded seek, then the first results merge.
    rows = [row for scope in scopes for state in states for row in conn.execute(
        f"{selection} JOIN intake_scoped_receipts AS scope_row USING (seq) WHERE scope_row.receipt_scope = ? "
        f"AND scope_row.state = ? AND scope_row.seq {bound} ? ORDER BY scope_row.seq {order} LIMIT ?",
        (scope, state, after, cap),
    )]
    return sorted(rows, key=lambda row: row["seq"], reverse=newest_first)[:cap]


def _list_receipts(
    conn: sqlite3.Connection, scopes: write_intake_access.Scopes, cap: int, *, details: bool,
    after: tuple[str, int] | None = None, registration: tuple[str, ...] = (),
) -> list[sqlite3.Row]:
    """Open saves in arrival order, then failed and kept saves newest first, after `after`.

    `registration` holds other scopes of the caller's client registration, for their failed and kept saves alone.
    """
    from .write_intake_kept import KEPT, KEPT_STATES

    segment, after_seq = after if after is not None else (_OPEN_SEGMENT, None)
    rows = []
    if segment == _OPEN_SEGMENT:
        rows = _seek_receipts(conn, scopes, _OPEN_STATES, after_seq, cap, newest_first=False, details=details)
    if len(rows) < cap:
        failed_after = after_seq if segment == _FAILED_SEGMENT else None
        ended = _seek_receipts(conn, scopes, (FAILED, *KEPT_STATES), failed_after, cap - len(rows),
                               newest_first=True, details=details)
        if registration:
            ended += _seek_receipts(conn, registration, (FAILED, KEPT), failed_after, cap - len(rows),
                                    newest_first=True, details=details)
        rows += sorted(ended, key=lambda row: row["seq"], reverse=True)[:cap - len(rows)]
    return rows


#: SQLite's largest rowid: a continuation past it names no save and cannot bind as a query value.
_MAX_SEQUENCE = 2**63 - 1


def _list_after(continuation: str | None) -> tuple[str, int] | None:
    """Read a list continuation: the segment and sequence of the last save the previous page listed."""
    if continuation is None:
        return None
    segment, digits = (continuation[:1], continuation[1:]) if isinstance(continuation, str) else ("", "")
    if (segment not in (_OPEN_SEGMENT, _FAILED_SEGMENT) or not digits.isdigit() or not digits.isascii()
            or len(digits) > len(str(_MAX_SEQUENCE)) or int(digits) > _MAX_SEQUENCE):
        raise OpError(
            "INVALID_REVIEW", "this queued-write continuation is not valid",
            "Pass the continuation from the previous queued-write list unchanged, or omit it to start again.",
        )
    return segment, int(digits)


def _open_before(conn: sqlite3.Connection, scopes: write_intake_access.Scopes, seq: int) -> int:
    """How many open saves arrived up to `seq`, so a later page continues their queue positions."""
    if scopes is None:
        return conn.execute("SELECT COUNT(*) FROM intake WHERE state IN (?, ?) AND seq <= ?",
                            (*_OPEN_STATES, seq)).fetchone()[0]
    return sum(conn.execute(
        "SELECT COUNT(*) FROM intake_scoped_receipts WHERE receipt_scope = ? AND state = ? AND seq <= ?",
        (scope, state, seq),
    ).fetchone()[0] for scope in scopes for state in _OPEN_STATES)


def _exact_reference_sequence(vault_root: Path, intake_id: str) -> int | None:
    """Identify the row before the release check without reading stored arguments or outcomes."""
    try:
        with _bounded_receipt_snapshot(vault_root) as conn:
            return conn.execute("SELECT (SELECT seq FROM intake WHERE id = ?)", (intake_id,)).fetchone()[0]
    except FileNotFoundError:
        return None


def read(
    vault_root: Path, ref: str | None = None, limit: int | None = None, *, principal: RequestPrincipal | None = None,
    continuation: str | None = None,
) -> dict[str, Any]:
    """`review_memory(mode="queued-write")`: one save by `ref`, or the open and failed saves."""
    scopes = _read_scope(principal)
    after = _list_after(continuation)
    if ref is not None:
        intake_id = context_refs.parse_ref(ref, NAMESPACE)
        if not intake_id:
            raise OpError(
                "INVALID_REVIEW",
                f"queued-write mode takes a ref of the form {REF_PREFIX}<id>",
                "Pass the queued_write.ref from the receipt, or omit ref to list saves.",
            )
        started_at = time.perf_counter()
        delivery = _RECEIPT_DELIVERY.get()
        signed = principal is not None and write_intake_access.needs_authoritative_release(principal)
        verified_at_transport = signed and delivery is not None and delivery.reference_started is not None
        if not verified_at_transport:
            _check_login(principal, exact=True)
        current = principal_record(principal) if principal is not None else None
        sequence = None
        if signed:
            try:
                sequence = _exact_reference_sequence(vault_root, intake_id)
            except _ScopedRetryUnavailable:
                # The store did not open within its allowance, so no row was read.
                raise _unchecked_reference(delivery if verified_at_transport else None) from None
            # Present and missing references get the same current-login check. Release
            # the metadata reader before issuer I/O and load payload only after approval.
            login = write_intake_access.release_state(principal, exact=True)
            if login is auth_sessions.OriginLogin.UNREADABLE:
                raise _unchecked_reference(delivery if verified_at_transport else None)
            if login is not auth_sessions.OriginLogin.VALID:
                raise reference_unavailable(started_at)
        from .write_intake_kept import KEPT, REDEEMING, unknown_columns
        from .write_intake_settle import named, unknown_step

        details = _stored_details_admitted(vault_root, principal)
        reach = _registration_reach(principal, details)
        row, position, kept, later, unconfirmed = None, None, None, False, None
        try:
            reader = _bounded_receipt_snapshot(vault_root) if signed else _store(vault_root, mode="read")
            with reader as conn:
                # AUTOINCREMENT prevents a replacement row from inheriting this lookup.
                if signed:
                    binding = conn.execute("SELECT principal FROM intake WHERE seq = ? AND id = ?",
                                           (sequence, intake_id)).fetchone()
                else:
                    conn.execute("BEGIN")
                    binding = conn.execute("SELECT principal FROM intake WHERE id = ?", (intake_id,)).fetchone()
                own = write_intake_access.exact_lookup_matches(conn, binding, current, scopes)
                # Another login's failed or kept save of the caller's registration, which the notice names to the caller
                # (`_registration_reach`); its other saves stay with their own login.
                if own or write_intake_access.in_range(binding, reach):
                    columns = _receipt_columns(full=True, details=details)
                    row = conn.execute(f"SELECT {columns} FROM intake WHERE id = ?", (intake_id,)).fetchone()
                    if row is not None and not own and row["state"] not in (FAILED, KEPT):
                        row = None
                    if row is not None and row["state"] in _OPEN_STATES and write_intake_access.row_matches(row, scopes):
                        position = _position(conn, row["seq"], scopes)
                    if row is not None:
                        kept = _kept_columns(conn, [row]).get(row["seq"])
                        later = row["state"] == FAILED and _later_save(conn, row["seq"])
                        if row["unresolved_effect"] and row["error_code"] == write_intake_access.UNKNOWN_EFFECT:
                            titled = details and _has_table(conn, "intake_titles")
                            title = "(SELECT title FROM intake_titles WHERE seq = intake.seq)" if titled else "NULL"
                            mark = conn.execute(
                                f"SELECT {unknown_columns(conn)} {title} AS title FROM intake WHERE id = ?", (intake_id,),
                            ).fetchone()
                            unconfirmed = unknown_step(mark["title"], read_first=bool(mark["read_first"]))
        except FileNotFoundError:
            row = None
        except _ScopedRetryUnavailable:
            # Foreign and missing references differ here by at most two alias reads, so this
            # retryable refusal reveals no row.
            raise _unchecked_reference(delivery if verified_at_transport else None) from None
        if row is None:
            raise reference_unavailable(started_at if signed else None)
        local_recovery = principal is None or principal.administrative_ingress
        view = _view(row, full=True, position=position, details=details,
                     local_recovery=local_recovery, kept=kept)

        summaries = {  # nosemgrep: ep-word-dict -- keyed by this store's own closed row states.
            QUEUED: "Accepted and waiting. Check the receipt for its outcome.",
            APPLYING: "Being applied now, not confirmed yet.",
            APPLIED: "Saved: the queued save was applied.",
            FAILED: "The queued save failed. Check its outcome and the refusal below before sending it again.",
            KEPT: f"Not saved: the save was refused, and its input is kept. {_KEPT_CHECK}",
            REDEEMING: "Being redeemed now, not confirmed yet.",
        }
        summary = summaries[view["state"]]
        if view.get("superseded"):
            if row["error_code"] == write_intake_access.UNKNOWN_EFFECT:
                summary = "Superseded: the save is closed."
                if view["input_kept"]:
                    summary += " Its input is kept for review."
            elif kept is not None and (not kept["kept_custody"] or kept["own_call"]):
                # Its own call landed: a failed row is closed only by its own call, and the settle
                # marks a kept row whose identical resend applied. Nothing is left to do for it.
                if kept["holds"]:
                    summary = ("Replaced: a later save to the same target went through, so nothing is "
                               "left to do for this one. Its input is still kept; the call below "
                               "redeems it only to put this version back.")
                elif view["input_kept"]:
                    summary = ("Replaced: a later save wrote the same target, so nothing is left to "
                               "do for this one. Its input is still kept.")
                else:
                    summary = ("Replaced: a later save wrote the same target, so nothing is left to "
                               "do for this one. Its input was not kept.")
            else:
                summary = ("Not saved: a later save to the same target replaced this one. Its input "
                           "is still kept, and the call below redeems it.")
                if view.get("input_kept") is False:
                    summary = ("Not saved: a later save wrote the same target. This save's input was "
                               "not kept.")
        if later:
            view.update(later_save=True)
            summary = f"The queued save failed, and a later save wrote the same target. {_LATER_SAVE_CHECK}"
        if view.get("fill") and view["state"] == KEPT:
            summary += f" {view['fill']}"
        if view["state"] == QUEUED and row["commit_reached"]:
            summary = "Accepted. The commit is unconfirmed."
        progress = _stored_files(view.get("outcome") if view["state"] != FAILED else view.get("error"))
        if progress is not None and view["state"] in _OPEN_STATES:
            summary = f"Partly saved: {progress[0]} of {progress[1]} files are stored. The service retries the rest."
        elif progress is not None and view["state"] == FAILED and row["queues_again"]:
            summary = (f"Partly saved: {progress[0]} of {progress[1]} files are stored. Send the same save again to "
                       "retry the rest, or dismiss this receipt to free the copies it keeps.")
        elif progress is not None and view["state"] == FAILED and view.get("error", {}).get("committed") is True:
            summary = (f"Partly saved: {progress[0]} of {progress[1]} files are stored. "
                       "Send the failed files again; dismiss this receipt to free the copies it keeps.")
        outcome = view.get("outcome")
        lead = _records_row_lead(outcome) if view["state"] == APPLIED else None
        if lead is not None:
            summary = lead
        unresolved = outcome.get("links_without_page") if view["state"] == APPLIED and isinstance(outcome, dict) else None
        if isinstance(unresolved, list) and unresolved and isinstance(unresolved[0], str):
            # The agent repeats the lead to the user, so a link value that is not yet a link comes first.
            summary = f"Saved. {unresolved[0]} names no page yet, so it is stored as text and links once a page with that name exists."
            if len(unresolved) > 1:
                summary += " Its outcome lists the other link values like it."
        if view["state"] == APPLIED and isinstance(outcome, dict) and outcome.get("mutated") is False:
            # A Records row that was already saved says so in its own outcome, which `lead` holds.
            summary = lead or "The queued save completed without making a new change. Check its result below."
            if outcome.get("capture_outcome") == "reused":
                summary = "This source was already saved. The queued save made no new change."
        if lead is None and view["state"] == APPLIED and isinstance(outcome, dict) and isinstance(
            read := outcome.get("words_read"), list
        ):
            summary = ". ".join((summary.rstrip("."), *(line.rstrip(".") for line in read if isinstance(line, str)))) + "."
        if view["state"] == FAILED and view.get("error", {}).get("cause") == write_intake_access.UNKNOWN_EFFECT and (
            progress is not None and progress[0]
        ):
            summary = (f"Partly saved: {progress[0]} of {progress[1]} files are stored. "
                       "The service could not confirm the rest. Check them before sending them again.")
        elif unconfirmed is not None:
            summary = f"Not confirmed: the save may have landed. {unconfirmed}"
            if view.get("left_files"):
                left = ", ".join(named(path) for path in view["left_files"])
                summary = f"Not confirmed: the save did not finish, and it left in the vault: {left}. {unconfirmed}"
        elif view["state"] == FAILED and row["error_code"] == write_intake_access.CONFIRMED_CLEANUP:
            summary = "Saved: the queued save was applied. Its follow-up failed."
        elif view["state"] == FAILED and row["error_code"] == INCOMPLETE_SAVE and progress is None and details:
            error = view.get("error") or {}
            summary = (f"Partly saved: {error.get('message')}. Send again only the rows that the refusal below "
                       "names, first fixing any it refused." if error.get("committed") is True else
                       "Nothing was saved. Fix the rejected rows that the refusal below names and send the save again.")
        elif view["state"] == FAILED and not details:
            summary = "The queued save failed. Its details are unavailable under the current access policy."
        elif view["state"] == KEPT and kept is not None and kept["holds"] and "redeem" not in view:
            summary = "Not saved: send the listed files again before redeeming this kept save."
        if row["inferred"]:
            summary = "The commit is unconfirmed. The target matched the save when checked."
        if verified_at_transport:
            delivery.reference_found = True
        answer: dict[str, Any] = {"user_summary": summary, "queued_write": view}
        if view["state"] == APPLIED and isinstance(outcome, dict):
            # Read at this lookup, not stored with the outcome: the page files keep catching up after it.
            from .mutation_terminal import projection_report, written_paths

            projection, blocker = projection_report(vault_root, written_paths(outcome))
            if projection is not None:
                answer["diagnostics"] = {"projection": projection}
            if blocker is not None:
                answer["user_summary"] = f"{summary} {blocker}."
        return answer
    cap = max(1, min(int(limit or _LIST_LIMIT), _LIST_LIMIT))
    details = _stored_details_admitted(vault_root, principal)
    # The save notice counts the failed and kept saves of the whole registration and names this list, so a caller that
    # may look one of them up by reference (`_registration_reach`) finds it here too, from as many other sign-ins as
    # the notice reads for its names.
    reach = _registration_reach(principal, details) if scopes is not None else None
    from .write_intake_kept import KEPT

    position = 0
    try:
        with _receipt_list_reader(vault_root, principal) as conn:
            counts = _counts(conn, scopes)
            held = _registration_counts(conn, reach, scopes or ())
            for states in held.values():
                for state, n in states.items():
                    counts[state] = counts.get(state, 0) + n
            open_kept = (_open_kept(conn, None if scopes is None else (*scopes, *held)) if counts.get(KEPT) else 0)
            # One extra row shows whether another page follows.
            rows = _list_receipts(conn, scopes, cap + 1, details=details, after=after, registration=tuple(held))
            kept = _kept_columns(conn, rows[:cap])
            later = _later_saves(conn, rows[:cap])
            titles = _titles(conn, rows[:cap], details=details)
            coverage = _coverage(write_intake_access.complete_coverage(conn, scopes))
            if after is not None and after[0] == _OPEN_SEGMENT and not coverage:
                position = _open_before(conn, scopes, after[1])
    except FileNotFoundError:
        counts, open_kept, rows, kept, later, titles, coverage = {}, 0, [], {}, set(), {}, {}
    more, rows = len(rows) > cap, rows[:cap]
    # Open saves come first in arrival order, so a running count of them is each one's place in arrival order.
    # Logins take turns, so a save can run before some of the saves counted ahead of it.
    items = []
    for row in rows:
        if row["state"] in _OPEN_STATES:
            position += 1
            items.append(_view(row, full=False, position=None if coverage else position, details=details))
        else:
            items.append(_view(row, full=False, position=None, details=details,
                               kept=kept.get(row["seq"])))
            if row["seq"] in later:
                items[-1]["later_save"] = True
        if row["seq"] in titles:
            items[-1]["title"] = titles[row["seq"]]
    page: dict[str, Any] = {
        "user_summary": _summary_line(counts, open_kept),
        "items": items,
        "counts": {state: counts.get(state, 0)
                   for state in (QUEUED, APPLYING, FAILED, APPLIED, KEPT)},
        "truncated": more,
        **coverage,
    }
    if more:
        last = rows[-1]
        page["continuation"] = (_OPEN_SEGMENT if last["state"] in _OPEN_STATES else _FAILED_SEGMENT) + str(last["seq"])
    return page


def _coverage(complete: bool) -> dict[str, Any]:
    if complete:
        return {}
    return {"coverage": "partial", "older_saves": OLDER_SAVES}


def status(vault_root: Path, *, principal: RequestPrincipal | None = None) -> dict[str, Any]:
    """Counts for `coordination_status`; ``unknown`` when the store cannot be read."""
    try:
        scopes = _read_scope(principal)
        try:
            with _receipt_list_reader(vault_root, principal, counts=True) as conn:
                counts = _counts(conn, scopes)
                if scopes is None:
                    oldest = conn.execute(
                        "SELECT MIN(accepted_at) FROM intake WHERE state IN (?, ?)", _OPEN_STATES
                    ).fetchone()[0]
                else:
                    rows = [row for scope in scopes for row in conn.execute(
                        "SELECT accepted_at FROM intake_scoped_receipts "
                        "WHERE receipt_scope = ? AND state IN ('queued', 'applying') ORDER BY accepted_at LIMIT 1",
                        (scope,),
                    )]
                    oldest = min((row[0] for row in rows), default=None)
                coverage = _coverage(write_intake_access.complete_coverage(conn, scopes))
        except FileNotFoundError:
            counts, oldest, coverage = {}, None, {}
    except (_ReceiptUnavailable, _ScopedRetryUnavailable):
        return {"state": "unknown"}
    except Exception:  # noqa: BLE001 - an unreadable store is a visible unknown, never zero
        log.warning("write intake status read failed", exc_info=True)
        return {"state": "unknown"}
    return {
        "state": "ready",
        "queued": counts.get(QUEUED, 0),
        "applying": counts.get(APPLYING, 0),
        "failed": counts.get(FAILED, 0),
        "oldest_open_age_seconds": None if oldest is None else round(time.time() - oldest, 1),
        **coverage,
    }


def _registration_counts(
    conn: sqlite3.Connection, reach: tuple[str, str] | None, scopes: tuple[str, ...],
) -> dict[str, dict[str, int]]:
    """The failed and kept saves of the caller's other sign-ins that its list shows, by scope and state.

    One range read, from as many other sign-ins as the save notice ranks for its names.
    """
    if reach is None:
        return {}
    from .write_intake_kept import KEPT
    from .write_intake_notice import _CANDIDATE_SCOPES

    found: dict[str, dict[str, int]] = {}
    for scope, state, n in conn.execute(
        "SELECT scope, state, n FROM intake_receipt_counts "
        "WHERE scope >= ? AND scope < ? AND state IN (?, ?) AND n > 0 ORDER BY scope LIMIT ?",
        (*reach, FAILED, KEPT, 2 * (_CANDIDATE_SCOPES + len(scopes))),
    ):
        if scope in scopes:
            continue
        if scope not in found and len(found) >= _CANDIDATE_SCOPES:
            break
        states = found.setdefault(scope, {})
        states[state] = states.get(state, 0) + n
    return found


def caller_saves(vault_root: Path, principal: RequestPrincipal) -> dict[str, Any]:
    """The caller's waiting saves and its failed-save split (`failed_saves`), read as its queued-write list reads.

    `withheld` for a caller whose saves no list shows, and `unknown` when the store, its scope index or the
    caller's login cannot be read; never a zero for either. `lists_all` says that the caller's list shows every
    login's saves.
    """
    from .write_intake_kept import GRACE_SECONDS, KEPT

    own = _unsettled_scopes(principal)
    try:
        scopes = _read_scope(principal)
    except _ReceiptUnavailable:
        own = None
    if own is None:
        return {"state": "withheld"}
    reach = _registration_reach(principal, _stored_details_admitted(vault_root, principal, record=False))
    try:
        with _receipt_list_reader(vault_root, principal, counts=True) as conn:
            if not write_intake_access.indexed(conn):
                # As in the reply block: until the index exists no split is known, and nothing else asks for it.
                if (drainer := drainer_for(vault_root)) is not None:
                    drainer.mark_scope_index_needed()
                return {"state": "unknown"}
            counts = _counts(conn, scopes)
            told_before = time.time() - GRACE_SECONDS
            split = failed_saves(conn, own, told_before)
            held = _registration_counts(conn, reach, scopes or ())
            if counts.get(KEPT):
                # The list shows the caller's own refused saves as well, from the moment that they are refused.
                split = replace(split, listed=split.listed + _open_kept(conn, own))
            if reach is not None:
                # The list shows this caller its registration's failed saves: its own under an older access
                # identifier, and the ones that its other sign-ins sent. One that no login is matched to yet may be
                # either, so it keeps its own count.
                shown = sum(states.get(FAILED, 0) for states in held.values()) - split.older - split.unmatched
                if any(KEPT in states for states in held.values()):
                    shown += _open_kept(conn, tuple(held), told_before)
                split = replace(split, listed=split.own, older=0, others_listed=min(split.others, max(0, shown)))
    except FileNotFoundError:
        counts, split = {}, FailedSaves(0, 0, 0, 0, True, ())
    except (_ScopedRetryUnavailable, _ReceiptUnavailable):
        # A login check that refuses or cannot finish is an unknown count, as `status` reads it, not a store fault.
        return {"state": "unknown"}
    except Exception:  # noqa: BLE001 - an unreadable store is a visible unknown, never zero
        log.warning("write intake could not count the caller's saves", exc_info=True)
        return {"state": "unknown"}
    return {"state": "ready", "waiting": counts.get(QUEUED, 0) + counts.get(APPLYING, 0), "failed": split,
            "lists_all": scopes is None}


# The lowest open `seq` of each open state is one seek on `intake_state`, whatever the queue's length.
_OLDEST_OPEN_SQL = (
    "SELECT MIN(accepted_at) FROM intake WHERE seq IN ("
    "SELECT MIN(seq) FROM intake WHERE state = ? UNION ALL SELECT MIN(seq) FROM intake WHERE state = ?)"
)
# A line on every recall waits no longer than this for the store; a wait that would pass it reads as unknown.
_OLDEST_OPEN_WAIT_SECONDS = 0.25


def oldest_open_age(vault_root: Path) -> float | None:
    """The age in seconds of the oldest queued or applying save, or None when none is open or the store cannot say.

    `status` counts every state and checks coverage, which a line on each recall must not pay for. This reads the
    lowest `seq` of each open state, one seek on `intake_state` each, and the `accepted_at` of that save: a `seq`
    rises with acceptance, so the lowest is the oldest open save. An unreadable store or a late answer is None,
    never 0, and an alarm needs a number.
    """
    row = _declaration_query(vault_root, _OLDEST_OPEN_WAIT_SECONDS, _OLDEST_OPEN_SQL, _OPEN_STATES, empty=(None,))
    return None if row is None or row[0] is None else round(time.time() - row[0], 1)


def dismiss(vault_root: Path, intake_id: str, *, effect_checked: bool = False) -> dict[str, Any]:
    """Remove one failed or kept save. Open or applied saves are not dismissed.

    A save that reached or may have reached its commit needs ``effect_checked``: the local owner
    confirms its effect was checked. The same save can then be sent again as a new save.
    """
    from . import write_intake_pins
    from .write_intake_kept import KEPT
    from .write_intake_settle import require_confirmation_available

    require_confirmation_available()
    named = context_refs.parse_ref(intake_id, NAMESPACE)
    intake_id = intake_id if named is None else named
    try:
        with _write(vault_root) as conn:
            row = conn.execute("SELECT state, error_code, commit_reached FROM intake WHERE id = ?",
                               (intake_id,)).fetchone()
            if row is None:
                raise OpError(
                    "QUEUED_WRITE_NOT_FOUND", f"no queued save {intake_id}", "List saves with `evermatter intake list`."
                )
            if row["state"] not in (FAILED, KEPT):
                raise OpError(
                    "QUEUED_WRITE_NOT_FAILED",
                    f"save {intake_id} is {row['state']}; only a failed or kept save can be "
                    "dismissed",
                    "Wait for it to be applied, or list saves with `evermatter intake list`.",
                )
            if not effect_checked and (row["commit_reached"] or row["error_code"] == "MUTATION_OUTCOME_UNKNOWN"):
                raise OpError(
                    "QUEUED_WRITE_EFFECT_RETAINED", "the queued save reached or may have reached its commit boundary",
                    "Check for the original effect, then dismiss it with "
                    "`evermatter intake dismiss <ref> --effect-checked` before sending it again.",
                )
            pins = write_intake_pins.held_by(conn, intake_id)
            kept_inputs = delete_rows(conn, intake_id)
    except FileNotFoundError:
        raise OpError(
            "QUEUED_WRITE_NOT_FOUND", f"no queued save {intake_id}", "List saves with `evermatter intake list`."
        ) from None
    if kept_inputs:
        release_inputs(vault_root)
    write_intake_pins.release(vault_root, pins)
    return {"dismissed": ref_for(intake_id)}


def delete_rows(conn: sqlite3.Connection, *intake_ids: str) -> bool:
    """Delete the named saves inside the caller's write transaction.

    Returns True when kept originals may need release.
    """
    if not intake_ids:
        return False
    _add_retry_indexes(conn)
    kept_inputs = conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE name = 'intake_input_preparations'"
    ).fetchone() is not None
    if kept_inputs:
        # A store whose last preparation predates the release trigger gains it before this
        # delete.
        from .write_intake_inputs import install_release

        install_release(conn)
    marks = ", ".join("?" for _ in intake_ids)
    conn.execute(f"DELETE FROM intake WHERE id IN ({marks})", intake_ids)
    return kept_inputs


def release_inputs(vault_root: Path) -> None:
    """Return the kept originals' bytes now, not at the drainer's next reclaim pass.

    Waits out a preparer, or the drainer's own pass that holds the shared lock file for a moment.
    """
    _reclaim_source_inputs(vault_root, lock_timeout=_DISMISS_RECLAIM_LOCK_SECONDS)
