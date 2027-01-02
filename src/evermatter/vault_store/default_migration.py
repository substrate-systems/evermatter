"""The shared backup-first migration that makes store mode the default.

Managed upgrade and first start call this one step so their backup, collection and vault-store
ordering cannot drift apart. It reuses the product backup, the collections migration and the
verified vault-store migration; it owns no storage format of its own.
"""

from __future__ import annotations

import errno
import logging
import os
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock
from filelock import Timeout as FileLockTimeout

from .. import cloud_cell, embedded_lease, state_paths, vault_backup, writer_lease
from ..cli_ops import OpError, remediation_for
from ..collection_store import admission as collection_admission
from ..collection_store import (
    authority,
    capability,
    connection,
    custody,
    handoff_state,
    preflight,
    served_import,
    takeover,
)
from ..governance.principal import library_scope
from . import availability, mode, ownership
from . import migrate as vault_migrate

log = logging.getLogger(__name__)

# A planning rate, not a measurement: what one page costs across both verifications, each of which reads it several
# times, on a machine that also does other work. It errs high: an outage that ends early costs nobody a wait, and a vault
# whose estimate is above the supervisor's limit moves by its owner's command instead of timing out at each upgrade.
_PLANNING_SECONDS_PER_PAGE = 0.06
# A planning allowance, not a measurement: the stop, the process start, the store's creation and the restart
# that every upgrade pays whatever the vault's size. Task 10.3's managed upgrade (2026-12-14) showed that they
# dominate a small vault's downtime, which the per-page rate alone put near zero.
_FIXED_SECONDS = 30.0
LOCK_FILENAME = "vault-store-default-migration.lock"
MIGRATION_IN_PROGRESS = "VAULT_STORE_MIGRATION_IN_PROGRESS"
BACKUP_INCOMPLETE = "VAULT_STORE_MIGRATION_BACKUP_INCOMPLETE"
ROLLED_BACK = "VAULT_STORE_ROLLED_BACK"
KEPT_IN_FILES = "VAULT_STORE_KEPT_IN_FILES"
#: The owner's lasting "no" in the service's environment. It binds the default move alone, not the owner's command.
KEEP_FILES_ENV = "EVERMATTER_KEEP_VAULT_IN_FILES"
#: Any other value keeps the files: a "no" that is spelled in an unexpected way must not move the vault.
_KEEP_FILES_OFF = frozenset({"", "0", "false", "no", "off"})  # nosemgrep: ep-word-set -- the closed off values of one flag
#: What each refusal names. It runs as printed, also on a vault that has no collection store yet.
OWNER_COMMAND = "evermatter store-mode migrate --apply --why 'the owner moves this vault'"
SETTINGS_OF_ANOTHER_VAULT = "VAULT_STORE_SETTINGS_OF_ANOTHER_VAULT"
OWNER_MOVE_STEPS = f"stop the service, run `evermatter backup run`, then run `{OWNER_COMMAND}`"
_COLLECTIONS_UNFINISHED = (
    "The step that moves the collections did not finish, and until it does, collections can refuse to be read or saved."
)
COLLECTIONS_UNFINISHED_MESSAGE = (
    f"{_COLLECTIONS_UNFINISHED} Stop the service and run `evermatter collections migrate --apply` with the operator credential. "
    'See "A pending migration" in docs/managed-service-upgrades.md.'
)


def _page_count(vault_root: Path) -> int:
    owned = Counter(file.ownership for file in ownership.iter_owned(vault_root))
    return owned[ownership.Ownership.PAGE]


def expected_downtime_seconds(pages: int) -> float:
    """The upfront estimate for a vault of ``pages`` pages: the fixed cost of any upgrade, plus the planning
    rate for each page."""
    if pages < 0:
        raise ValueError("pages must be nonnegative")
    return round(_FIXED_SECONDS + _PLANNING_SECONDS_PER_PAGE * pages, 1)


def _kept_in_files() -> bool:
    return os.environ.get(KEEP_FILES_ENV, "").strip().lower() not in _KEEP_FILES_OFF


def refuse_against_the_owner(root: Path) -> None:
    """An owner who said no, or who went back to files, stays there: only their own command moves the vault.

    A supervisor asks it before the operator credential, so a missing credential never hides the owner's choice.
    """
    if _kept_in_files():
        raise OpError(
            KEPT_IN_FILES,
            f"{KEEP_FILES_ENV} keeps this vault in files, so no upgrade moves it; "
            f"when you want that, {OWNER_MOVE_STEPS}",
        )
    with library_scope():
        went_back = mode.rolled_back(root)
    if went_back:
        raise OpError(
            ROLLED_BACK,
            "this vault went back to files with `store-mode rollback`, so no upgrade moves it again; "
            f"when you want that, {OWNER_MOVE_STEPS}",
        )


def journal_refusal(error: Exception) -> str:
    """Return a store-move refusal that can go into a unit's journal."""
    code = getattr(error, "code", None)
    if not isinstance(code, str) or not code.isascii() or not code.isidentifier():
        code = type(error).__name__
    if isinstance(error, vault_migrate.MigrationRefusal):
        return f"{error.code}: {error.journal_reason}"
    # These codes are raised with fixed text by owner-choice checks, governance admission and the operator probe.
    if code in (KEPT_IN_FILES, ROLLED_BACK, availability.GOVERNANCE_CATALOG, availability.GOVERNANCE_BUSY,  # nosemgrep: ep-word-membership -- closed refusal codes
                "SCHEMA_FENCE_OPERATOR_UNAVAILABLE"):
        return " ".join(filter(None, (str(error), getattr(error, "remediation", None))))
    if code == vault_backup.NOT_CONFIGURED:
        return f"{code}: configure a backup target for this vault first."
    if code in (vault_backup.BACKUP_NOT_RECENT, BACKUP_INCOMPLETE):
        return f"{code}: take a complete backup with `evermatter backup run`, then try again."
    if isinstance(error, vault_backup.BackupError):
        return f"{code}: run `evermatter backup status` in a private terminal for details."
    if code == MIGRATION_IN_PROGRESS:
        return f"{code}: wait for the other migration to finish, then try again."
    if code == "COLLECTION_MARKER_MALFORMED":
        return f"{code}: the collection marker cannot be read. {vault_migrate.PRIVATE_MOVE_PREFLIGHT}"
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return "ENOSPC: free space for the move, then try again."
    # The table's remedies are fixed text for a code. The refusal's own words can name a page.
    if remedy := remediation_for(code):
        return f"{code}: {remedy}"
    return (f"{code}: {vault_migrate.PRIVATE_MOVE_PREFLIGHT} If it finds nothing, {OWNER_MOVE_STEPS}, "
            "which shows the whole reason.")


def downtime_estimate(vault_root: Path) -> dict:
    """The page count and expected downtime of a move that can succeed, or the refusal that it would meet.

    A managed upgrade asks this while the new worker runs, and stops that worker again only for an answer. So
    it runs the move's own checks, which change nothing, and raises what they raise. The one that needs each page's
    text asks the word index here, and reads the pages after the stop, before anything moves. Requests wait, so
    the backup's configuration and record, which are local reads, come before the walk, and the repository, which
    can be remote, comes last. A supervisor of an earlier release calls it by this name too and reads a failed
    call as a refusal.
    """
    root = Path(vault_root).resolve()
    with library_scope():
        if mode.store_mode_active(root):
            return _estimate(root)
        # First, so that nobody configures a backup only to learn that the vault stays on files anyway.
        refuse_against_the_owner(root)
        vault_backup.require_recent(root)
        pages = vault_migrate.preflight(root, creates_store=True, while_serving=True)["pages"]
        preflight.candidates(root)
        preflight.coordinator_capability()
        vault_backup.require_ready(root)
        return _estimate(root, pages=pages)


def in_store(vault_root: Path) -> dict:
    """What the records say lives in the store now: whether the pages do, how many collections do, and whether the
    step that moves the collections still has to finish, because the vault refuses every collection until then.
    ``collections_set_aside`` is present only when a stopped swap left no live store beside the one it set aside."""
    root = Path(vault_root).resolve()
    with library_scope():
        marker = authority.read_marker(root)
        return {
            "pages": mode.store_mode_active(root),
            "collections": 0 if marker is None else len(authority.parse_marker(root, marker)["collections"]),
            "collections_unfinished": collections_unfinished(root),
            **({"collections_set_aside": True} if handoff_state.left(root)[1] == handoff_state.ASIDE else {}),
        }


def _estimate(root: Path, *, pages: int | None = None) -> dict:
    """The page count and expected downtime; it walks the vault only when the caller has not counted the pages."""
    if mode.store_mode_active(root):
        return {"pages": 0, "store_mode": True, "downtime": {"expected_seconds": 0.0}}
    pages = _page_count(root) if pages is None else pages
    return {
        "pages": pages,
        "store_mode": False,
        "downtime": {
            "expected_seconds": expected_downtime_seconds(pages),
            "basis": (
                f"an estimate, not a measurement of this vault: a planning allowance of {_FIXED_SECONDS:g} s "
                "for the stop, the process start, the store's creation and the restart, plus a planning rate "
                f"of {_PLANNING_SECONDS_PER_PAGE} s a page, scaled by page count; a slow backup target adds to it"
            ),
        },
    }


def migration_plan(vault_root: Path) -> dict:
    """The work and expected downtime the caller states before the shared step starts."""
    root = Path(vault_root).resolve()
    rows, pending, store_ids = preflight.candidates(root)
    store = connection.store_path(root)
    return {
        **_estimate(root),
        "collections": {
            "pending": len(pending),
            "stored": len(store_ids),
            "blocked": sum(row["status"] == "blocked" for row in rows),
        },
        "collection_store": {"exists": store.exists(), "created": not store.exists()},
    }


def _settings_name_another_vault(root: Path) -> bool:
    """Whether this process's environment, and so its lease settings, is another vault's."""
    named = os.environ.get("EVERMATTER_VAULT_PATH", "").strip()
    if not named or embedded_lease.brings_own_settings(root):
        return False
    path = Path(named).expanduser()
    try:
        return not os.path.samefile(path, root)  # one folder can have several spellings
    except OSError:
        return path.resolve() != root


def require_own_settings(root: Path) -> None:
    """Refuse a move that would take the fence of the vault that the settings name; that vault then refuses every save."""
    if _settings_name_another_vault(root):
        raise OpError(
            SETTINGS_OF_ANOTHER_VAULT,
            "EVERMATTER_VAULT_PATH names another vault, whose saves use these lease settings",
            "Set EVERMATTER_VAULT_PATH and EVERMATTER_WRITER_LEASE_VAULT_ID to this vault's own values, then run the "
            "command again.",
        )


def _lease_of_another_vault(root: Path) -> str | None:
    """Why this process's lease settings belong to a vault other than the new one, or None when they are unused.

    A new store takes the coordinator's fence for its lease id. A file-mode vault that saves under the same id then
    refuses every save, until it gets another lease id or the new vault goes back to files and exports its
    collections. A false refusal leaves the new vault in files.
    """
    if _settings_name_another_vault(root):
        return ("EVERMATTER_VAULT_PATH names another vault, whose saves use these lease settings; "
                f"to move the new vault later, set its own settings, then run `{OWNER_COMMAND}`")
    # A lease id that no vault ever saved under has no fencing token.
    lease = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env()).status()
    if lease.fencing_token or lease.collection_store_fence_generation is not None:
        return ("a vault already saves under this EVERMATTER_WRITER_LEASE_VAULT_ID; "
                f"to move the new vault later, give it an id of its own, then run `{OWNER_COMMAND}`")
    return None


def new_vault_stays_in_files(vault_root: Path) -> str | None:
    """Why the new vault ``vault_root`` stays on files whatever coordinator it has, or None.

    ``init`` asks this before it makes a coordinator: a vault on files that had a lease database of its own would be
    refused under the coordinator that its owner configures later.
    """
    if not capability.vault_store_enabled():
        return f"this release has not enabled {capability.VAULT_STORE_V1}"
    if capability.vault_store_migration_platform_refusal() is not None:
        return "store mode is not yet supported on this platform"
    if cloud_cell.cloud_mode_enabled():
        return "a Cloud cell moves only when its operator starts the move"
    if _kept_in_files():
        return f"{KEEP_FILES_ENV} keeps vaults in files"
    with library_scope():
        placed = custody.verify(vault_root, entering=True)
    return None if placed.verified else f"{placed.reason}. Only a vault outside every synced folder, with its saved state on a local drive, moves into the store"


def new_vault_refusal(vault_root: Path) -> str | None:
    """Why this process cannot put the new vault ``vault_root`` in the store, or None when it can."""
    if (reason := new_vault_stays_in_files(vault_root)) is not None:
        return reason
    try:
        availability.require_supported_lease()
        # Creating the store sets the coordinator's fence, which only the operator credential may do.
        writer_lease.configured_schema_fence_operator_client()
        # A coordinator that this process brought holds this vault alone, and it raises for another vault.
        if embedded_lease.shares_lease() and embedded_lease.embed_local(vault_root):
            return None
        return _lease_of_another_vault(Path(vault_root).resolve())
    except ValueError as error:  # a lease setting that is incomplete or no value it can have
        return str(error)
    except connection.CollectionStoreError as error:
        return error.reason
    except OpError as error:
        return " ".join(filter(None, (str(error), error.remediation)))


def _unfinished_import(root: Path) -> dict | None:
    """The intent of a collections step that put its store in place and did not finish, or None."""
    intent = served_import.pending_intent(root)
    return intent if intent is not None and intent["kind"] == authority.MIGRATE else None


def collections_unfinished(vault_root: Path) -> bool:
    """Whether a file-mode vault refuses its collections because the step that moves them did not finish."""
    return not mode.store_mode_active(vault_root) and _unfinished_import(Path(vault_root).resolve()) is not None


def unfinished_collections_notice(vault_root: Path) -> str | None:
    """Explain a verified pending transfer without masking the refusal that led to the check."""
    try:
        with library_scope():
            unfinished = collections_unfinished(vault_root)
    except Exception:  # noqa: BLE001 - an unreadable outcome must never replace the command's own error
        return None
    if not unfinished:
        return None
    if finish := embedded_lease.unfinished_move(vault_root):  # its own coordinator needs no operator credential
        return f"{_COLLECTIONS_UNFINISHED} {finish}"
    return COLLECTIONS_UNFINISHED_MESSAGE


def _move_collections(root: Path) -> dict:
    """Run the collections step, or finish the one that ended early, and refuse to go on past an unfinished one.

    The published store counts every collection as stored while its fence, copy or marker is still owed. The pages
    refuse until those are done, and only this step can do them."""
    unfinished = _unfinished_import(root)
    first = not connection.store_path(root).exists() or (
        unfinished is not None and unfinished["expected_marker"] is None)
    result = collection_admission.migrate_route(root, step="apply", create_empty=first)
    if _unfinished_import(root) is not None:
        raise connection.CollectionStoreError(
            takeover.SYNC_PENDING, "the collections are in the store, but their copy or marker is not finished; "
            "run the same step again")
    return result


def finish_collections(vault_root: Path) -> None:
    """Finish the collections step that a stopped or failed move left, so that the vault answers for them again."""
    root = Path(vault_root).resolve()
    with _migration_owner(root):
        if collections_unfinished(root):
            _move_collections(root)


@contextmanager
def _collections_answer_after_a_failure(root: Path):
    """Finish the collections step of a move that fails in this block, once, before its error goes on.

    The vault refuses every collection while that step is unfinished, and the service that starts next cannot finish
    it. The failed step can still hold the lease, for one TTL at most. A step that fails again stays unfinished, and
    `in_store` says so.
    """
    try:
        yield
    except Exception:
        try:
            if collections_unfinished(root):
                embedded_lease.wait_for_predecessor(writer_lease.LeaseConfig.from_env())
                _move_collections(root)
        except Exception as error:  # noqa: BLE001 - the move's own error is the one to report
            log.warning("the collections step of a failed move did not finish (%s)", type(error).__name__)
        raise


def _migrate_store_contents(root: Path, *, why: str, plan: dict, cell_admitted: bool = False) -> dict:
    """Migrate collections and pages after the caller has satisfied this use's backup rule."""
    # Before the collections move: a refusal that the pages would meet must not leave them behind.
    vault_migrate.preflight(root, cell_admitted=cell_admitted, creates_store=True)
    store_exists = connection.store_path(root).exists()
    collections_result = None
    collections_migrated = 0
    if plan["collections"]["pending"] or not store_exists or _unfinished_import(root) is not None:
        collections_result = _move_collections(root)
        collections_migrated = len(collections_result.get("collection_ids") or ())
    elif plan["collections"]["blocked"]:
        # No collection can move, so the step does not run; its result still names each blocked collection.
        rows, _pending, store_ids = preflight.candidates(root)
        collections_result = {**preflight.report(rows, store_ids), "step": "skipped"}

    migration = vault_migrate.apply_route(root, why=why, cell_admitted=cell_admitted)
    return {
        **{key: value for key, value in plan.items() if key != "collection_store"},
        "status": "migrated",
        "collections": collections_result,
        "collection_store": {
            "created": not store_exists,
            "collections_migrated": collections_migrated,
        },
        "migration": migration,
        "in_store": in_store(root),
    }


def _migration_lock(root: Path) -> FileLock:
    """The per-vault owner lock for the whole backup-and-migration step."""
    return FileLock(
        state_paths.ensure_vault_state_dir(root) / LOCK_FILENAME,
        timeout=0,
        thread_local=False,
    )


def _already_store(root: Path) -> dict:
    return {"status": "already-store", **_estimate(root)}


@contextmanager
def _migration_owner(root: Path):
    """Hold the per-vault owner lock; only its acquisition refusal means another owner runs."""
    lock = _migration_lock(root)
    try:
        lock.acquire()
    except FileLockTimeout as error:
        raise OpError(
            MIGRATION_IN_PROGRESS,
            "another process is migrating this vault; wait for it to finish, then start again",
        ) from error
    try:
        yield
    finally:
        lock.release()


def migrate_new_vault(vault_root: Path, *, why: str) -> dict:
    """Migrate a vault that init has just created; its scaffold is reproducible, so no backup runs."""
    root = Path(vault_root).resolve()
    with _migration_owner(root):
        if mode.store_mode_active(root):
            return _already_store(root)
        with _collections_answer_after_a_failure(root):
            return _migrate_store_contents(root, why=why, plan=migration_plan(root))


def migrate_for_owner(vault_root: Path, *, why: str, aliases_from: Path | None = None) -> dict:
    """The owner's own ``store-mode migrate --apply``: the pages' migration, after the store that it needs.

    A vault without collections has no collection store, and ``collections migrate`` has nothing to move there and
    creates none. So this step creates it, as the default move does, and the result then holds that step's report,
    with each collection that stays in files. It takes no backup, and it ignores the setting that keeps a vault in files.

    It refuses under the settings of another vault: the move takes the fence of their lease id, and the vault that
    they name then refuses every save. It cannot see a lease id that two vaults share, because this vault has saved
    under its own.
    """
    root = Path(vault_root).resolve()
    require_own_settings(root)
    if embedded_lease.embed_local(root, operator=True):
        # This command is the one that finishes a killed `init`, whose lease runs on for up to one TTL.
        embedded_lease.wait_for_predecessor(writer_lease.LeaseConfig.from_env())
    moved = {}
    with _migration_owner(root):
        if not connection.store_path(root).is_file() or _unfinished_import(root) is not None:
            # Before the store: a refusal that the pages would meet must not leave a new store behind.
            vault_migrate.preflight(root, creates_store=True)
            moved = {"collections": _move_collections(root)}
        return {**vault_migrate.apply_route(root, why=why, aliases_from=aliases_from), **moved}


def migrate_on_cell(vault_root: Path, *, why: str) -> dict:
    """Migrate a Cloud cell's vault in cell-init, on its upgrade hold's migrate key.

    The hold's restore point is the safety copy: cellctl renders the key only after a tagged off-node backup of
    the stopped cell succeeded, so no product backup runs here. File collections and an absent collection store
    are handled as the default migration handles them.
    """
    root = Path(vault_root).resolve()
    with _migration_owner(root):
        if mode.store_mode_active(root):
            return _already_store(root)
        return _migrate_store_contents(root, why=why, plan=migration_plan(root), cell_admitted=True)


def migrate_by_default(vault_root: Path, *, why: str) -> dict:
    """Back up, migrate file collections, create the collection store, then migrate the vault.

    Every refusal propagates with the code of the step that produced it. After a rollback it moves
    nothing. Backup is otherwise deliberately first even when a later preflight would refuse: the
    owner must never be asked to choose between the migration's safety copy and its refusal evidence.
    """
    root = Path(vault_root).resolve()
    with _migration_owner(root):
        if mode.store_mode_active(root):
            return _already_store(root)
        refuse_against_the_owner(root)
        require_own_settings(root)
        plan = migration_plan(root)
        # The migration runs with the worker stopped under its own deadline, so it never waits for another flight
        # and leaves the backup's upkeep to the service.
        backup = vault_backup.run_now(root, wait=0, only_backup=True)
        entry = backup.get("backup") if isinstance(backup, dict) else None
        if isinstance(entry, dict):
            state = entry.get("state")
            code = entry.get("code")
            snapshot_id = entry.get("snapshot_id")
        else:
            state, code, snapshot_id = None, None, None
        if state != vault_backup.COMPLETE or not (isinstance(snapshot_id, str) and snapshot_id):
            if state is None:
                state_text = "not recorded"
            elif state == vault_backup.COMPLETE:
                state_text = "complete without a snapshot id"
            else:
                state_text = f"{state}{f' ({code})' if code else ''}"
            message = (
                f"the backup taken before the migration is {state_text}, not complete, so the vault stays "
                "in file mode; fix the backup target, then start the migration again"
            )
            raise OpError(BACKUP_INCOMPLETE, message, remediation="fix the backup target, then start the migration again")
        with _collections_answer_after_a_failure(root):
            return {"backup": backup, **_migrate_store_contents(root, why=why, plan=plan)}
