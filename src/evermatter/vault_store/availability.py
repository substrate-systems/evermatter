"""Protect the pages of a vault in store mode (OpenSpec make-vault-store-canonical, task 1.6).

A store-mode vault keeps its pages in the collection store, so each path that would serve stale
Markdown, copy pages to another host, or swap the live store for a copy without pages must refuse.
A file-mode vault takes none of these branches: every answer starts from ``mode.store_mode_active``,
which reads the manifest first and never opens the store of a file-mode vault.
"""

from __future__ import annotations

import logging
from contextlib import closing
from pathlib import Path

from .. import embedded_lease, state_migration
from ..cli_ops import OpError
from ..collection_store import capability, connection, schema
from . import mode

log = logging.getLogger(__name__)

NOT_SERVED = "VAULT_STORE_NOT_SERVED"
OFF_THREAD = "VAULT_STORE_OFF_THREAD"
SERVICE_REQUIRED = "VAULT_STORE_SERVICE_REQUIRED"
PAGES_AT_RISK = "VAULT_STORE_PAGES_AT_RISK"
STORE_ELSEWHERE = "VAULT_STORE_ELSEWHERE"
CLAIM_DISPLACED = "VAULT_STORE_CLAIM_DISPLACED"
CLAIM_UNKNOWN = "VAULT_STORE_CLAIM_UNKNOWN"
WRITER_UNROUTED = "VAULT_STORE_WRITER_UNROUTED"
FOLDER_UNSETTLED = "VAULT_STORE_FOLDER_UNSETTLED"
PATH_UNOWNED = "VAULT_STORE_PATH_UNOWNED"
KIND_CHANGE = "VAULT_STORE_KIND_CHANGE"
GOVERNANCE_CATALOG = "VAULT_STORE_GOVERNANCE_CATALOG"
GOVERNANCE_BUSY = "VAULT_STORE_GOVERNANCE_BUSY"

ROLLBACK = "`evermatter store-mode rollback`"
ROLLBACK_HELD = (
    "Stop the service and run `evermatter store-mode rollback --apply --export-held "
    "--export-to EXPORT_DIR --why REASON` on this state root."
)
ELSEWHERE_REASON = (
    "The vault's replica says another state root holds this vault's pages in the collection store, "
    "so a file-mode service here would write Markdown beside them."
)
ELSEWHERE_REASON_LOCAL = (
    "This folder is a copy, or its saved state is gone: another folder or computer holds this vault's pages in "
    "its own store."
)


def elsewhere_remedy(order) -> str:
    """What the owner does about ``VAULT_STORE_ELSEWHERE``: the release command and the claim id.

    ``order`` is what the replica's marker says (``marker.Order``). A decision names the claim to
    release. A store bit with no decision is a claim from a build older than the register, which
    ``--claim legacy`` releases. A decision that this build cannot read has no id to name, so the
    owner needs a build that reads it, or the holder's rollback.
    """
    from .marker import LEGACY_CLAIM

    start = (
        f"Start the service on the state root that holds the store, or run {ROLLBACK} there and "
        "let the replica sync back to this machine."
    )
    if not order.known:
        return (
            f"{start} This replica's store-mode decision is in a form that this build cannot read, "
            "so `evermatter store-mode release` is not available: use a build that reads it."
        )
    claim = LEGACY_CLAIM if order.decision is None else order.decision.id
    if embedded_lease.local_install():
        return (
            "To use the vault there, open it there. To use it here, close every Evermatter window and service of "
            f"this vault and run `evermatter store-mode release --apply --claim {claim} --why REASON`. This folder "
            "then works from its Markdown files, which hold the pages up to the last write that reached them. You "
            "give up what the other place saved and did not write to these files, and if both places share this "
            "folder, the other one stops opening the vault. If this vault has a configured coordinator, set its "
            f"lease settings and EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN first, or run {ROLLBACK} on the state "
            "root that holds the store."
        )
    return (
        f"{start} If that root is gone, stop every service, set "
        "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN and run "
        f"`evermatter store-mode release --apply --claim {claim} --why REASON` on this root."
    )


def elsewhere_error(order) -> connection.CollectionStoreError:
    """The refusal for a root that another root's store claim stands against."""
    reason = ELSEWHERE_REASON_LOCAL if embedded_lease.local_install() else ELSEWHERE_REASON
    return connection.CollectionStoreError(STORE_ELSEWHERE, f"{reason} {elsewhere_remedy(order)}")


def require_supported_lease() -> None:
    """Refuse a lease setup under which a store-mode vault could lose its pages.

    The capability fence, the head exchange and takeover all live in the coordinator, so store mode
    needs one, and its authority must stay on this host, which ``LeaseConfig.from_env`` enforces. A
    false refusal costs the owner a restart with the lease environment set; the check lives here so
    activation and serving read one answer.
    """
    from .. import writer_lease
    from ..collection_store import admission

    try:
        config = writer_lease.LeaseConfig.from_env()
    except writer_lease.LeaseSettingsRefused as refused:
        raise connection.CollectionStoreError(refused.code, refused.reason) from None
    if not config.enabled:
        raise admission.coordination_required("store mode")


def require_no_governance_catalog(vault_root: Path) -> None:
    """Refuse a vault whose governance store is at schema v4, the schema that holds an enrolled catalog.

    A store-mode write commits its pages first and publishes the catalog after the commit. Nothing
    repairs a publication that fails or is killed there, so the catalog would stay behind the store:
    a restricted caller could still find a trashed or newly restricted page. The migration refuses a
    file-mode vault whose owner enrolled a catalog. The start also refuses a store-mode vault that a
    build without this check migrated at v4; rollback returns it to files.

    A store at a schema newer than this build reads refuses with the same code: the check fails closed
    on a schema it cannot validate. A store that a lock keeps unreadable past the read's wait refuses
    with its own retryable code, because a lock is the one unreadable state that ends while the
    service runs, and nothing reads the store again after the start. No release writes above v4, and
    governance writes never hold a lock that keeps readers out (the store is in WAL mode), so both
    refusals are rare and cost a retry. An absent store passes, and so does one unreadable for another
    reason: the governed reads fail closed on it.
    """
    from ..governance import schema_v4
    from ..governance import store as governance_store

    try:
        version = governance_store.authorization_session_schema_version(vault_root)
    except governance_store.GovernanceStoreNewerSchema:
        raise connection.CollectionStoreError(
            GOVERNANCE_CATALOG,
            "this vault's governance store has a schema newer than this build reads, so it may hold an "
            f"enrolled governance catalog that store mode cannot admit: start the build that wrote it, or "
            f"keep the pages in files ({ROLLBACK} on a store-mode vault)") from None
    except governance_store.GovernanceStoreContended:
        raise connection.CollectionStoreError(
            GOVERNANCE_BUSY,
            "this vault's governance store stayed locked while Evermatter read its schema, so it cannot tell "
            "whether store mode may serve this vault: run the same command again once the governance "
            "command or migration that holds the store ends") from None
    except governance_store.GovernanceStoreUnreadable:
        version = None
    if version is not None and version >= schema_v4.SCHEMA_USER_VERSION:
        raise connection.CollectionStoreError(
            GOVERNANCE_CATALOG,
            "this vault's governance store is at schema v4, and store mode admits no enrolled governance "
            f"catalog: keep the pages in files ({ROLLBACK} on a store-mode "
            "vault), or, as a destructive rollback with the service offline, run "
            "`evermatter governance-schema status`, then `evermatter governance-schema downmigrate` with "
            "the activation state digest it shows")


def require_servable(vault_root: Path, *, operator: bool = False) -> None:
    """Admit a store-mode vault on a supported build with a single-host writer lease.

    A root that lost its store claim cannot serve stale pages or commit new writes.
    An unreadable decision needs a compatible build. File mode warns about an
    interrupted mode change and checks whether another root holds the store. A
    vault with its own coordinator gets it in both modes, because its collection
    store stays under the fence after a rollback of its pages. Such a vault whose
    folder a person renamed gets its state directory at the new path first.
    """
    from . import moved_folder

    embedded_lease.embed_local(vault_root, operator=operator)
    if not mode.store_mode_active(vault_root) and moved_folder.take_over(vault_root):
        embedded_lease.embed_local(vault_root, operator=operator)
    if not mode.store_mode_active(vault_root):
        inconsistency = marker_inconsistency(vault_root)
        if inconsistency is not None:
            log.warning("%s", inconsistency)
        require_no_store_elsewhere(vault_root)
        return
    require_supported_lease()
    if not capability.vault_store_enabled():
        raise connection.CollectionStoreError(
            NOT_SERVED,
            f"this vault's pages live in the collection store and this build cannot serve them: run {ROLLBACK} "
            "to return them to files, or start a build that serves store mode")
    require_claim_standing(vault_root)
    require_no_governance_catalog(vault_root)


def require_claim_standing(vault_root: Path) -> None:
    """Refuse a store-mode root whose store claim was displaced or cannot be read.

    Such a root must neither answer from its store nor write to it, because another root holds the pages. This
    is the part of ``require_servable`` that needs no lease environment, so a terminal command that reads the
    store or leaves it alone can ask for it alone.
    """
    from . import marker

    claim = marker.view(vault_root).claim(in_store_mode=True)
    if claim == marker.DISPLACED:
        raise connection.CollectionStoreError(
            CLAIM_DISPLACED, f"This root's store claim no longer stands. {ROLLBACK_HELD}"
        )
    if claim == marker.UNKNOWN:
        raise connection.CollectionStoreError(
            CLAIM_UNKNOWN,
            "This build cannot read the store-mode decision. "
            f"Use a compatible build before you roll back. {ROLLBACK_HELD}",
        )


def require_no_store_elsewhere(vault_root: Path) -> None:
    """Refuse to start a file-mode service on a vault that another state root holds in store mode.

    It prevents this service from writing Markdown beside pages that the other root's store owns. A
    false refusal needs a replica that says store after the owner rolled back and before the new
    replica arrives, and the owner's way out is to let the replica sync, to run the rollback's
    hand-back again or, when the holder is gone, to release its claim. Only a readable replica that
    says store refuses: an absent or unreadable one is a normal state of a synced vault.
    """
    from . import marker

    found = marker.conflict(vault_root)
    if found is not None:
        raise elsewhere_error(found.order)


def marker_inconsistency(vault_root: Path) -> str | None:
    """Name the crash state in which the manifest records store mode but the store does not hold it.

    Activation records the manifest id before its store commit and rollback drops it after its own, so
    a crash between the two leaves the id beside no store file, no ``store_mode`` row or a row that
    says file. ``store_mode_active`` reads that as file mode, and rerunning the activation or the
    rollback settles it, so this reports and never refuses. A vault without the id never opens its store.
    A manifest that cannot be read is no such state: ``StateMigrationManifestError`` surfaces to the caller.
    """
    if not state_migration.vault_store_recorded(vault_root):
        return None
    if mode.store_mode_active(vault_root):
        return None
    return (f"The vault state manifest records {state_migration.VAULT_STORE_COMPATIBILITY_ID} but the collection "
            f"store does not hold store mode, as an interrupted activation or rollback leaves it: this vault "
            f"serves its pages from files, and {ROLLBACK} settles the records")


def page_writer(vault_root: Path):
    """The collection store writer that a governed batch commits through; None for file mode.

    A store-mode vault never gets a Markdown write: a write that reached disk would put bytes where
    the store holds the pages, so this raises the first cause that applies: the serving thread, a
    takeover still pending, a recorded divergence, then a write that did not come through the store
    thread.
    """
    in_store_mode, refusal = _write_state(vault_root)
    if refusal is not None:
        raise refusal
    if not in_store_mode:
        return None
    from ..collection_store.preview import bound_writer

    return bound_writer(Path(vault_root).resolve())


def _write_state(vault_root: Path):
    """Whether the vault is in store mode, and the refusal that a write to it gets."""
    if not mode.store_mode_active(vault_root):
        return False, None
    from ..collection_store import runtime, takeover
    from ..collection_store.preview import bound_writer

    root = Path(vault_root).resolve()
    server = runtime._SERVERS.get(root)
    if server is not None:
        if server.runtime is None:
            return True, server.unserved()
        pending = server.runtime._takeover
        if pending is not None:
            error = pending.error()
            return True, OpError(
                error.code, error.reason,
                "Writes resume once a person has chosen." if error.code == takeover.DIVERGED
                else "Writes resume once the takeover settles."
            )
    bound = bound_writer(root)
    if bound is not None:
        # The writer that the commit uses reads the fence: a fresh reader would cost a connection
        # open under the vault mutation boundary on every write.
        reason = schema.divergence_reason(bound.connection)
    else:
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            reason = schema.divergence_reason(reader)
    if reason is not None:
        return True, OpError(
            "COLLECTION_STORE_DIVERGED",
            reason,
            f"{takeover.OWN_CHOICE}." if embedded_lease.shares_lease()
            else "The owner reconciles the store with maintain_memory mode collections-store-adopt-local.",
        )
    if bound is None:
        # Waiting for the store thread from here, under the mutation boundary, would deadlock it, so
        # a commit never waits for it: a write from another thread is refused, an invariant and
        # not a retry. A background media writer reaches the store thread by hopping before its
        # commit (``vault_store.media.on_store_thread``), which holds the writer binding then.
        return True, OpError(
            OFF_THREAD,
            "this write reached a store-mode vault outside the thread that serves its store",
            "Send the request to the service that serves this vault. "
            f"Run {ROLLBACK} to return the pages to files.",
        )
    return True, None


def refuse_page_loss(vault_root: Path, operation: str) -> None:
    """Refuse a step that would replace the live store with a copy that holds no pages.

    The reverse export, the takeover adopt and the staged migration all install a store built from
    collection tables alone. In store mode that deletes the pages, which only a rollback may move.
    """
    if mode.store_mode_active(vault_root):
        raise connection.CollectionStoreError(
            PAGES_AT_RISK,
            f"{operation} would replace this vault's collection store with a copy that holds no pages: "
            f"run {ROLLBACK} first")


def unrouted(operation: str, why: str):
    """The refusal of a governed write with no store form yet, raised before it changes anything.

    It prevents a write that would put bytes on disk where the store holds the pages: the importer
    would then adopt them as an outside edit, and the store and the files would disagree. A false
    refusal costs the owner one rollback to run that single operation on files, and the message
    names the operation and the reason so the owner can tell a gap from a mistake.
    """

    return OpError(
        WRITER_UNROUTED,
        f"{operation} cannot change a store-mode vault yet: {why}",
        f"Run {ROLLBACK} to return the pages to files, repeat {operation}, then migrate again.",
    )
