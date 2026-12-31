"""A Cloud cell's move between file mode and store mode, in cell-init, on its upgrade hold's key.

cellctl admits a cell at the start of an upgrade hold, records a tagged off-node restore point, and only then
renders one Secret field to cell-init: ``migrate:<id>`` or ``rollback:<id>``, where ``<id>`` is that restore
point's restic snapshot id. cell-init acts on a key at most once per id. Its record lives in ``/data/cell-init``,
outside the backup roots (``vault`` and ``host``), so a restore of the restore point cannot erase a consumed id:
a stale key that a refused Secret kept, or a node reboot that re-runs cell-init, stays inert.

The record holds the consumed ids, each attempt's action, outcome code and id, and the last outcome code. An id
is recorded before the action starts, so a kill mid-action never acts twice; the next start names the
interrupted attempt. A start with no key keeps the last code, and a record that cannot be read reads "unknown"
and acts on no key. Readiness reports the vault's mode, read from the store, and the last code.

A new cell starts in the store. cellctl sets ``EVERMATTER_CLOUD_STORE_CREATE=1`` on cell-init for a volume that has
never served, and cell-init keeps its own creation record beside the key record, bound to the cell's id:

- ``pending`` is durable before the new vault's scaffold is published at its final path. Until the record says
  ``done``, every start goes on with the move into the store and cell-init fails, so the service never starts.
- ``done`` is written once the vault is in store mode. From then on a start that finds no vault refuses: the vault is
  lost, and a new one would begin a second history.

The record never decides the mode of a vault that exists. The vault says that itself, also after a rollback on the
cell's key or a restore, and its own marker refuses a start whose store is gone.

A cell with no creation record keeps the mode that it has.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import log_events

log = logging.getLogger(__name__)

#: The cell-init key, delivered in one Secret field to cell-init alone (env_compat maps the `EXOMEM_` name).
KEY_ENV = "EVERMATTER_CLOUD_STORE_MIGRATION"
RECORD_DIRECTORY = "cell-init"
RECORD_NAME = "store-record.json"
RECORD_VERSION = 1
#: Set by cellctl on cell-init alone, for a volume that has never served: the new vault starts in the store.
CREATE_ENV = "EVERMATTER_CLOUD_STORE_CREATE"
CREATION_NAME = "store-creation.json"
PENDING, DONE = "pending", "done"
_CREATION_STATES = (PENDING, DONE)  # nosemgrep: ep-word-set -- the closed states of cell-init's own record
#: The key's two actions, a closed protocol that cellctl renders (`<action>:<restic snapshot id>`).
#: tests/test_cell_store.py parses cellctl's rendered Secret and env with this module, so the copies stay in step.
MIGRATE, ROLLBACK = "migrate", "rollback"
_ACTIONS = (MIGRATE, ROLLBACK)  # nosemgrep: ep-word-set -- closed key protocol shared with cellctl
# A restic snapshot id: hexadecimal, short (8) or full (64) form. A format check, not a meaning.
_SNAPSHOT_ID = re.compile(r"[0-9a-f]{8,64}")
#: How many attempts the record keeps; the consumed ids are all kept.
_ATTEMPTS_KEPT = 100

MIGRATED = "CELL_STORE_MIGRATED"
ROLLED_BACK = "CELL_STORE_ROLLED_BACK"
STARTED = "CELL_STORE_STARTED"
INTERRUPTED = "CELL_STORE_INTERRUPTED"
KEY_INVALID = "CELL_STORE_KEY_INVALID"
NOT_RELEASED = "CELL_STORE_NOT_RELEASED"
SPACE_SHORT = "CELL_STORE_SPACE_SHORT"
ALREADY_STORE = "CELL_STORE_ALREADY_STORE"
ALREADY_FILE = "CELL_STORE_ALREADY_FILE"
FAILED = "CELL_STORE_FAILED"
#: Refusals of a cell that was created in the store. Each one stops the start. A created cell that lost its store
#: but not its vault refuses with ``VAULT_STORE_ELSEWHERE``, as every store-mode vault does.
CREATION_INVALID = "CELL_STORE_CREATION_INVALID"
STORE_LOST = "CELL_STORE_LOST"
#: The readiness value when the mode or the record cannot be read. A closed protocol value; no attempt reads null.
UNKNOWN = "unknown"
#: The attempt's and the readiness block's count of collections that a successful move left in files.
COLLECTIONS_IN_FILES = "collections_in_files"
#: The readiness block's word for a cell that serves its pages and refuses its collections.
COLLECTIONS_REFUSED = "refused"
#: Per vault, why this serving process could not open the store of a file-mode cell's collections; absent when it did.
_store_not_opened: dict[Path, str] = {}


class RecordUnreadable(Exception):
    """The record exists and cannot be read, so no consumed id can be trusted."""


class CreationRefused(Exception):
    """A cell that was created in the store, or is being created there, cannot start; ``code`` is a fixed code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Key:
    action: str
    id: str
    retry_after: str | None = None


def parse_key(raw: str) -> Key | None:
    action, _, suffix = raw.strip().partition(":")
    retry_after, _, ident = suffix.rpartition(":")
    if ":" in suffix and not re.fullmatch(r"[a-f0-9]{64}", retry_after):
        return None
    if action not in _ACTIONS or not _SNAPSHOT_ID.fullmatch(ident):
        return None
    return Key(action, ident, retry_after or None)


def record_path(vault_root: Path) -> Path:
    """``/data/cell-init/store-record.json`` beside the cell's vault, outside both backup roots."""
    return Path(vault_root).parent / RECORD_DIRECTORY / RECORD_NAME


def read_record(vault_root: Path) -> dict:
    path = record_path(vault_root)
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeError:
        raise RecordUnreadable("not UTF-8") from None
    except FileNotFoundError:
        return {"v": RECORD_VERSION, "consumed": [], "attempts": [], "last": None}
    except OSError as error:
        raise RecordUnreadable(type(error).__name__) from None
    try:
        record = json.loads(raw)
    except ValueError:
        raise RecordUnreadable("not JSON") from None
    if (not isinstance(record, dict) or record.get("v") != RECORD_VERSION
            or not isinstance(record.get("consumed"), list) or not isinstance(record.get("attempts"), list)
            or not (record.get("last") is None or isinstance(record.get("last"), str))):
        raise RecordUnreadable("unknown shape")
    attempts, consumed = record["attempts"], record["consumed"]
    if ("last" not in record or any(not isinstance(i, str) or not _SNAPSHOT_ID.fullmatch(i) for i in consumed)
            or len(attempts) != min(len(consumed), _ATTEMPTS_KEPT)
            or any(not isinstance(item, dict) or item.get("id") != ident
                   or item.get("action") not in _ACTIONS or not isinstance(item.get("outcome"), str)
                   or not item["outcome"] for item, ident in zip(attempts, consumed[-_ATTEMPTS_KEPT:], strict=True))
            or record["last"] != KEY_INVALID and record["last"] != (attempts[-1]["outcome"] if attempts else None)):
        raise RecordUnreadable("inconsistent attempt record")
    return record


def _retry_after(record: dict, vault_root: Path) -> str | None:
    """The reference that a new attempt must name, or None when a listed cell may simply start one."""
    # Expose an attempt reference to the operator without publishing the restic snapshot id on readiness.
    if not record["attempts"]:
        return None
    if record["last"] in (MIGRATED, ROLLED_BACK, ALREADY_STORE, ALREADY_FILE) and not _undone(record, vault_root):
        return None
    return hashlib.sha256(("cell-store-retry:" + record["attempts"][-1]["id"]).encode("ascii")).hexdigest()


def _write_record(vault_root: Path, record: dict) -> None:
    _write_json(record_path(vault_root), record)


def _sync_directory(path: Path) -> None:
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _write_json(path: Path, record: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{RECORD_NAME}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(record, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
        _sync_directory(path.parent.parent)  # the record's directory may be new
    finally:
        Path(temporary).unlink(missing_ok=True)


def creation_path(vault_root: Path) -> Path:
    """The creation record, beside the key record and outside both backup roots."""
    return record_path(vault_root).with_name(CREATION_NAME)


def creation_state(vault_root: Path) -> str | None:
    """How far this cell's creation in the store is, or None for a cell that was not created there.

    The record answers two questions only: whether a creation is unfinished, and whether a volume without a vault
    once held one. The mode of a vault that exists is the vault's own to say, also after a rollback or a restore.
    A record that cannot be read, or that names another cell, refuses: guessing "not created there" would let
    a cell whose creation is unfinished start on files.
    """
    from . import cloud_cell

    try:
        record = json.loads(creation_path(vault_root).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise CreationRefused(CREATION_INVALID) from None
    if (not isinstance(record, dict) or record.get("v") != RECORD_VERSION
            or record.get("state") not in _CREATION_STATES
            or record.get("cell") != cloud_cell.configured_cell_id()):
        raise CreationRefused(CREATION_INVALID)
    return record["state"]


def _write_creation(vault_root: Path, state: str) -> None:
    from . import cloud_cell

    _write_json(creation_path(vault_root),
                {"v": RECORD_VERSION, "cell": cloud_cell.configured_cell_id(), "state": state})


def admit_creation(vault_root: Path) -> None:
    """Refuse a creation in the store that this build could not finish, before a scaffold is built."""
    from .collection_store import capability

    if not capability.vault_store_cloud_enabled():
        raise CreationRefused(NOT_RELEASED)


def begin_creation(vault_root: Path) -> None:
    """Record ``pending`` durably; cell-init calls it before the new vault's scaffold takes its final path."""
    _write_creation(vault_root, PENDING)


def _finish_creation(vault_root: Path) -> None:
    """Move the new vault into the store, then record ``done``. Every failure leaves ``pending`` for the next start.

    No restore point is needed. The record says ``pending`` only for a vault that cell-init itself scaffolded on a
    volume that held none, and cell-init completes only after ``done``, so no service has accepted a save yet: the
    vault holds the scaffold alone, which cell-init can build again.
    """
    from . import embedded_lease
    from .cli_ops import OpError
    from .collection_store.connection import CollectionStoreError
    from .vault_store import default_migration, mode

    admit_creation(vault_root)
    try:
        if not mode.store_mode_active(vault_root):  # a kill after the commit left only the record to write
            embedded_lease.embed("init", vault_root, operator=True)
            default_migration.migrate_on_cell(vault_root, why="a new cell starts in the store")
        active = mode.store_mode_active(vault_root)
    except (OpError, CollectionStoreError) as error:
        raise CreationRefused(error.code) from error
    except Exception as error:  # noqa: BLE001 - a named code; the next start goes on from `pending`
        _log_store_event(logging.ERROR, "cell_store_step_failed", error)
        raise CreationRefused(FAILED) from error
    if not active:
        raise CreationRefused(FAILED)
    _write_creation(vault_root, DONE)


def _withdraw_creation(vault_root: Path) -> None:
    """Forget an unfinished creation of a cell that has a recorded backup, so the vault stays on its files.

    An image from before the record serves such a vault on files, so the vault can hold a person's pages. Only the
    operator's key, which comes with a restore point, may move those.
    """
    path = creation_path(vault_root)
    path.unlink()
    _sync_directory(path.parent)
    log_events.log_event(log, logging.WARNING, "cell_store_creation_withdrawn")


def require_finished_creation(vault_root: Path) -> None:
    """Refuse to serve a cell whose creation in the store is unfinished: its vault may still be on files."""
    if creation_state(vault_root) == PENDING:
        raise CreationRefused(FAILED)


def holds_created_store(vault_root: Path) -> bool:
    """Whether this vault is in the store, or belongs to a cell whose store is unfinished or gone. An import may
    not replace it."""
    from .collection_store.connection import CollectionStoreError
    from .vault import _is_vault
    from .vault_store import availability, mode

    state = creation_state(vault_root)
    if state == PENDING or mode.store_mode_active(vault_root):
        return True
    if state is None:
        return False
    if not _is_vault(vault_root):
        return True
    try:
        availability.require_no_store_elsewhere(vault_root)
    except CollectionStoreError:
        return True
    return False


def _attempt(record: dict, key: Key, outcome: str) -> None:
    record["attempts"] = [*record["attempts"], {
        "action": key.action, "id": key.id, "outcome": outcome,
        "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }][-_ATTEMPTS_KEPT:]
    record["last"] = outcome


def _undone(record: dict, vault_root: Path) -> bool:
    """Whether a restore put back the mode that the last successful attempt left: the cell moved, did not become
    ready in time and was restored. That attempt failed, whatever its own code says."""
    from .vault_store import mode

    try:
        active = mode.store_mode_active(vault_root)
    except Exception:  # noqa: BLE001 - an unreadable mode proves no undo; readiness reports it as unknown
        return False
    return (record["last"] == MIGRATED and not active) or (record["last"] == ROLLED_BACK and active)


def run(vault_root: Path, *, host_root: Path, key: str | None) -> str | None:
    """Settle an interrupted attempt, then act on ``key`` once per id; returns the last outcome code.

    Every refusal keeps the vault in the mode it had and is the attempt's outcome code. None means no key
    was ever acted on.
    """
    _finish_interrupted(vault_root, host_root)
    try:
        record = read_record(vault_root)
    except RecordUnreadable:
        return UNKNOWN
    attempts = record["attempts"]
    if attempts and attempts[-1]["outcome"] == STARTED:
        # The process that recorded it died mid-action; its id stays consumed and the vault is in one mode.
        attempts[-1] = {**attempts[-1], "outcome": INTERRUPTED}
        record["last"] = INTERRUPTED
        _write_record(vault_root, record)
    if record["last"] == INTERRUPTED:
        # Its private copy of the notes would take the room that a retry needs, and go into every backup.
        from .vault_store import migrate

        with contextlib.suppress(OSError):
            migrate.remove_stale_staging(vault_root)
    if not key or not key.strip():
        return record["last"]
    parsed = parse_key(key)
    if parsed is None:
        if _retry_after(record, vault_root):
            return record["last"]
        if record["last"] != KEY_INVALID:
            record["last"] = KEY_INVALID
            _write_record(vault_root, record)
        return KEY_INVALID
    if parsed.id in record["consumed"] or parsed.retry_after != _retry_after(record, vault_root):
        return record["last"]
    record["consumed"] = [*record["consumed"], parsed.id]
    _attempt(record, parsed, STARTED)
    _write_record(vault_root, record)  # the id is consumed before anything acts
    outcome = _act(vault_root, host_root, parsed)
    record["attempts"][-1] = {**record["attempts"][-1], "outcome": outcome}
    if outcome == MIGRATED:
        record["attempts"][-1][COLLECTIONS_IN_FILES] = _collections_in_files(vault_root)
    record["last"] = outcome
    _write_record(vault_root, record)
    return outcome


def _collections_in_files(vault_root: Path) -> int | None:
    """How many collections the move left in files, or None when that cannot be read. The pages move even when
    one collection's import refuses, and then every collection stays in files."""
    from .collection_store import preflight

    try:
        rows, pending, _ = preflight.candidates(vault_root)
    except Exception:  # noqa: BLE001 - the vault has moved; an unreadable count is reported as unknown
        return None
    return len(pending) + sum(row["status"] == "blocked" for row in rows)


def _act(vault_root: Path, host_root: Path, key: Key) -> str:
    from .cli_ops import OpError
    from .collection_store import capability
    from .collection_store.connection import CollectionStoreError
    from .vault_store import mode

    # A build without the release still takes a moved cell back.
    if key.action == MIGRATE and not capability.vault_store_cloud_enabled():
        return NOT_RELEASED
    try:
        active = mode.store_mode_active(vault_root)
        if key.action == MIGRATE:
            if active:
                return ALREADY_STORE
            if (shortfall := space_shortfall(vault_root)) is not None:
                return shortfall
            return _migrate(vault_root, key)
        if not active:
            return ALREADY_FILE
        return _rollback(vault_root, host_root, key)
    except OpError as error:
        return error.code
    except CollectionStoreError as error:
        return error.code
    except Exception as error:  # noqa: BLE001 - a named code, never a crash that blocks the cell's start
        # The class alone: a message can carry a page's name.
        _log_store_event(logging.ERROR, "cell_store_step_failed", error)
        return FAILED


def _migrate(vault_root: Path, key: Key) -> str:
    from . import embedded_lease
    from .vault_store import default_migration

    embedded_lease.embed("init", vault_root, operator=True)
    default_migration.migrate_on_cell(vault_root, why=f"cell upgrade hold, restore point {key.id}")
    return MIGRATED


def _rollback(vault_root: Path, host_root: Path, key: Key) -> str:
    from . import embedded_lease
    from .vault_store import rollback

    embedded_lease.embed("init", vault_root, operator=True)
    # Under the host root, so the next backup carries the audit trail and the canonicity records.
    rollback.apply_route(
        vault_root, export_to=host_root / "store-rollback" / key.id,
        why=f"cell upgrade hold, restore point {key.id}", export_held=True, export_aliased=True, rebuild=False,
    )
    return ROLLED_BACK


def required_bytes(vault_root: Path) -> int:
    """The room a migration asks for in the state directory. A close estimate, not a bound.

    The staged store, the live store and the live store's write-ahead log each hold every page and the copied
    sidecar rows, because the install is one transaction. The verification projects every page once more. The
    derivation it verifies against is gone before the install. SQLite's checkpoint after the commit can add more,
    and it waits when there is no room. A shortfall keeps file mode, which costs only a later hold.
    """
    from . import epistemic_graph, lexstore, memory_refs
    from .vault_store import ownership

    pages = sum(
        owned.stat.st_size for owned in ownership.iter_owned(vault_root, include_relations=True)
        if owned.ownership in (ownership.Ownership.PAGE, ownership.Ownership.RELATIONS)
    )
    sidecars = 0
    for path in (lexstore.lexical_path(vault_root), epistemic_graph.sidecar_path(vault_root),
                 memory_refs.sidecar_path(vault_root)):
        for suffix in ("", "-wal"):
            try:
                sidecars += os.stat(f"{path}{suffix}").st_size
            except OSError:
                pass
    return 3 * (pages + sidecars) + pages


def free_bytes(vault_root: Path) -> int:
    from . import state_paths

    return shutil.disk_usage(state_paths.ensure_vault_state_dir(vault_root)).free


def space_shortfall(vault_root: Path) -> str | None:
    return SPACE_SHORT if free_bytes(vault_root) < required_bytes(vault_root) else None


def readiness_block(vault_root: Path | None) -> dict[str, str | int | None]:
    """The readiness answer's ``vault_store`` block, as cellctl's ``cell_readiness`` reads it: ``mode``, read
    from the store, and ``last_outcome``, cell-init's last code, null before any attempt. For the operator,
    ``collections_in_files`` says how many collections the last move left in files; it is absent when none.
    ``collections`` is ``refused``, with its code, while a cell that serves its pages from files refuses its
    collections; it is absent when they answer."""
    from .vault_store import mode

    if vault_root is None:
        return {"mode": UNKNOWN, "last_outcome": UNKNOWN}
    try:
        current = mode.STORE_MODE if mode.store_mode_active(vault_root) else mode.FILE_MODE
    except Exception:  # noqa: BLE001 - an unreadable mode is reported, never guessed
        current = UNKNOWN
    try:
        record = read_record(vault_root)
    except RecordUnreadable:
        return {"mode": current, "last_outcome": UNKNOWN}
    block = {"mode": current, "last_outcome": record["last"]}
    if current == mode.STORE_MODE and record["last"] == MIGRATED:
        left = record["attempts"][-1].get(COLLECTIONS_IN_FILES, 0)
        if left != 0:
            block[COLLECTIONS_IN_FILES] = left if isinstance(left, int) and left > 0 else UNKNOWN
    if current == mode.FILE_MODE and (code := _collections_refused(vault_root)):
        block |= {"collections": COLLECTIONS_REFUSED, "collections_code": code}
    if retry := _retry_after(record, vault_root):
        block["retry_after"] = retry
    return block


def _collections_refused(vault_root: Path) -> str | None:
    """Why a file-mode cell refuses its collections, read from the state itself, or None when they answer.

    The last outcome stays the same after a later start finished the step, so it cannot say this.
    """
    from .collection_store import takeover
    from .vault_store import default_migration

    try:
        unfinished = default_migration.collections_unfinished(vault_root)
    except Exception as error:  # noqa: BLE001 - a store that cannot be read answers for no collection
        return getattr(error, "code", None) or type(error).__name__
    return takeover.SYNC_PENDING if unfinished else _store_not_opened.get(Path(vault_root))


def _finish_interrupted(vault_root: Path, host_root: Path) -> None:
    """Return a vault whose mode change died between its records to plain file mode, and finish what a rollback
    still owes its replica or its store file.

    The leftover store id fails the backup check, and without a backup no restore point can admit a retry.
    A failure here keeps the cell serving its files, as it did before, and the next start tries again.
    """
    from .vault_store import marker, mode

    current = mode.state(vault_root)
    if current == mode.STORE_MODE:
        return
    try:
        if current == mode.FILE_MODE and marker.rollback_owes(vault_root) is None:
            return
        from . import embedded_lease
        from .vault_store import rollback

        with _cell_owner("cell-init"):
            embedded_lease.embed("init", vault_root, operator=True)
            # The store holds no page here, so the route clears the records and writes no export. It keeps the
            # collections, whose only current rows may already live in this store.
            rollback.apply_route(vault_root, export_to=host_root / "store-rollback" / "interrupted",
                                 why="cell-init clears an interrupted mode change", rebuild=False)
    except Exception as error:  # noqa: BLE001 - the vault serves from its files in either case
        _log_store_event(logging.WARNING, "cell_store_interrupted_change_kept", error)


def run_in_cell(
    vault_root: Path, *, host_root: Path, key: str | None, backed_up: bool = False
) -> dict[str, str | int | None]:
    """cell-init's store step, as the cell's owner: act on the key, then open the vault's store when it has one.

    A volume with a store opens it under cell-init's own coordinator, which holds the operator
    credential, so the first fence cut after a restore onto a fresh coordinator database is an operator's.
    A store-mode vault whose store cannot open refuses the start with its own code, as the service would. A
    file-mode vault starts all the same: its pages are in files, and only its store collections stay refused.
    A new cell whose creation is pending moves into the store first, unless it already has a recorded backup.
    """
    from . import embedded_lease
    from .collection_store.connection import CollectionStoreError
    from .vault_store import cli_fence, mode

    creation = creation_state(vault_root)
    if creation == PENDING and backed_up and not mode.store_mode_active(vault_root):
        _withdraw_creation(vault_root)
        creation = None
    _finish_pending_import(vault_root)
    if creation == PENDING or (key and key.strip()) or _may_hold_store(vault_root):
        with _cell_owner("cell-init"):
            if creation == PENDING:
                _finish_creation(vault_root)
            if key and key.strip():
                _finish_pending_create(vault_root)
            run(vault_root, host_root=host_root, key=key)
    else:
        # Nothing acts and no store opens, so the start needs no owner identity (nor the cell id it names).
        run(vault_root, host_root=host_root, key=key)
    if not mode.store_mode_active(vault_root):
        _finish_pending_import(vault_root)  # what this start's own move left, when it failed after its first try
        open_collections_of_files(vault_root, "init", operator=True)
        return readiness_block(vault_root)
    embedded_lease.embed("init", vault_root, operator=True)
    try:
        _open_store(vault_root, "cell-init", operator=True)
    except CollectionStoreError as refused:
        raise cli_fence.StoreFenceRefusal(refused.code, refused.reason) from None
    return readiness_block(vault_root)


#: What a sound store answers while another process of the cell writes it. The next save asks again.
STORE_HELD = frozenset({"WRITER_LEASE_REQUIRED", "COLLECTION_STORE_BUSY", "COLLECTION_STORE_SERVICE_ACTIVE"})


def _may_hold_store(vault_root: Path) -> bool:
    """`embedded_lease.holds_store`, false when a file-mode vault's marker cannot be read."""
    from . import embedded_lease
    from .vault_store import mode

    if mode.store_mode_active(vault_root):
        return True
    try:
        return embedded_lease.holds_store(vault_root)
    except Exception:  # noqa: BLE001 - `open_collections_of_files` logs the cause
        return False


def _cell_owner(surface: str):
    """Act as the cell's owner on this surface."""
    from . import cloud_cell
    from .governance.principal import OWNER_AUDIENCE, RequestPrincipal, request_scope

    return request_scope(RequestPrincipal(audience_id=OWNER_AUDIENCE, surface=surface,
                                          issuer_family=f"cloud-cell:{cloud_cell.configured_cell_id()}"))


def _open_store(vault_root: Path, surface: str, *, operator: bool) -> None:
    """Admit the vault's store under this process's coordinator, finish a create that an ended process left in it,
    and hand it back. Neither an unfinished create nor a copy that kept entries hold makes the store unusable: the
    serving process finishes both."""
    from . import embedded_lease, writer_lease
    from .collection_store import admission

    with _cell_owner(surface):
        opened = admission.store_mode_route(vault_root, surface, lambda session, token, writer: None,
                                            operator=operator, report_held_publication=True, resume_create=True)
    if opened.get("lease") == "expires":
        # The hand-back could not finish, so this step's lease would refuse the process's first request.
        embedded_lease.wait_for_predecessor(writer_lease.LeaseConfig.from_env())


def _finish_pending_import(vault_root: Path) -> None:
    """Finish the collections step of a move that ended or failed after its store was in place.

    Until then the vault refuses every collection, and neither the serving process nor a rollback can end that. A
    failure here leaves the pages served and the next start tries again.
    """
    from . import embedded_lease, writer_lease
    from .vault_store import default_migration

    try:
        if not default_migration.collections_unfinished(vault_root):
            return
    except Exception:  # noqa: BLE001 - a store that cannot be read is named where it is opened
        return
    try:
        with _cell_owner("cell-init"):
            embedded_lease.embed("init", vault_root, operator=True)
            # A step of this process that failed can still hold the lease, for one TTL at most.
            embedded_lease.wait_for_predecessor(writer_lease.LeaseConfig.from_env())
            default_migration.finish_collections(vault_root)
    except Exception as error:  # noqa: BLE001 - see above
        _log_store_event(logging.ERROR, "cell_store_import_unfinished", error)


def _finish_pending_create(vault_root: Path) -> None:
    """Finish a create that an ended process left, so that the key's move does not refuse over it.

    An interrupted move leaves a pending entry too, which `_finish_pending_import` finishes. Any failure is left to
    the move and to the opening after it, which name it.
    """
    from . import embedded_lease
    from .collection_store import authority, connection

    try:
        store = connection.store_path(vault_root)
        if not store.exists():
            return
        with closing(connection.open_head_reader(store)) as reader:
            if not authority.routine_create(authority.pending_create(reader)):
                return
        embedded_lease.embed("init", vault_root, operator=True)
        _open_store(vault_root, "cell-init", operator=True)
    except Exception as error:  # noqa: BLE001 - see above
        _log_store_event(logging.WARNING, "cell_store_create_unfinished", error)


def _lease_outlasts_a_holder() -> bool:
    """Whether the writer lease ends later than any live process can have set it.

    A holder renews for one TTL at a time. Only a clock that ran ahead and was set back leaves a later end, and a
    process that waited for it would refuse every page save until then."""
    from . import writer_lease

    try:
        config = writer_lease.LeaseConfig.from_env()
        ends = writer_lease.LeaseCoordinatorClient(config).status().expires_at
        return ends is not None and ends > time.time() + config.ttl_seconds
    except Exception:  # noqa: BLE001 - an unreadable lease proves nothing, so the store's own answer stands
        return False


def _log_store_event(level: int, event: str, error: Exception) -> str:
    """Log what a store operation raised, by its code: a Cloud cell's log keeps an event's fields alone."""
    code = getattr(error, "code", None) or type(error).__name__
    log_events.log_event(log, level, event, fields={"code": code})
    return code


def open_collections_of_files(vault_root: Path, role: str, *, operator: bool = False) -> None:
    """Start this process's coordinator for a file-mode vault whose collections are in its store.

    The pages are in files. So whatever is wrong with the store, its marker, its lease database or the volume, this
    logs it and leaves the process without a coordinator: pages are read and saved, and the store's collections
    stay refused. A store that another process of the cell holds is not broken, so its coordinator stays, unless its
    lease ends later than a live holder's can.
    """
    from . import embedded_lease

    if role == "serve":
        _store_not_opened.pop(Path(vault_root), None)
    try:
        if embedded_lease.holds_store(vault_root):
            embedded_lease.embed(role, vault_root, operator=operator)
            _open_store(vault_root, f"cell-{role}", operator=operator)
    except Exception as error:  # noqa: BLE001 - a file-mode cell serves its pages whatever its store does
        if getattr(error, "code", None) in STORE_HELD and not _lease_outlasts_a_holder():
            _log_store_event(logging.WARNING, "cell_store_held", error)
            return
        code = _log_store_event(logging.ERROR, "cell_store_not_opened", error)
        if role == "serve":
            _store_not_opened[Path(vault_root)] = code
        embedded_lease.withdraw()


def embed_for_serving(vault_root: Path) -> None:
    """Start the serving process's coordinator, when the vault's pages or collections are in its store."""
    from . import embedded_lease
    from .vault_store import mode

    if mode.store_mode_active(vault_root):
        embedded_lease.embed("serve", vault_root)
    else:
        open_collections_of_files(vault_root, "serve")
