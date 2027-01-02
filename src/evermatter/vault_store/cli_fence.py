"""Which CLI subcommands touch a vault's pages, and the refusal that a store-mode vault gives them (OpenSpec make-vault-store-canonical, task 3.1).

The registry path checks store admission in ``product_invoke`` (``availability.require_servable``). The
subcommands that ``evermatter.__main__`` dispatches before that path read or write pages, projections or
file-mode indexes themselves, so a store-mode vault would answer them from the Markdown that the store
replaced. Each subcommand declares here what it touches, and each declared handler calls ``require`` with the
vault it resolved, at the point where it resolves it. The declaration lives here, not in ``__main__``, because
the handlers that resolve a vault sit in other modules, and the lean ``cell-media-*`` routes must not load the CLI.

A ``STORE`` entry serves a store-mode vault itself. A ``RETIRED`` entry refuses one for good, and its refusal says
why: the service has its own route for the job, store mode has no such job, or no store-mode route exists yet and
the owner rolls the vault back. A ``PAGES`` entry is unfinished: it refuses a store-mode vault because the
command works outside the service, and another task of the change owns its store route. A refusing entry names
the command or tool the owner can use.

Each subcommand also declares whether it reads the vault's managed pages, so that none reads a `root` vault as
`nested`. ``evermatter.__main__`` binds the vault that ``--vault`` or ``EVERMATTER_VAULT_PATH`` names before any subcommand
runs, and leaves a failure to the subcommand, so that status and doctor report it. A ``PAGES``, ``RETIRED`` or
``STORE`` handler binds the vault it resolved in ``require``, and refuses a layout it cannot read in its own format.
A ``NONE`` or ``SELF_FENCED`` handler that reads pages without ``require`` declares ``reads_pages``, and
``refuse_unread_layout`` refuses it before it runs.
"""

from __future__ import annotations

import enum
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

# The operation's own module, not `served_import`: the fence runs before every CLI command and must not load the store.
from ..collection_store.import_operation import OPERATION as IMPORT_OPERATION

#: The refusal code of a ``PAGES`` or ``RETIRED`` command on a store-mode vault.
REFUSED = "VAULT_STORE_CLI_REFUSED"


class VaultAccess(enum.Enum):
    #: Reads and writes no page, projection or file-mode index, so a store-mode vault changes nothing for it.
    NONE = "none"
    #: Reads or writes pages, projections or file-mode indexes outside the service: a store-mode vault refuses it.
    PAGES = "pages"
    #: Reaches pages only through code that refuses a store-mode vault itself, at the steps that need it.
    SELF_FENCED = "self-fenced"
    #: Serves a store-mode vault itself, reading and writing pages through the store or touching none, so
    #: ``require`` still refuses an unreadable manifest, a displaced or unreadable store claim, and a file-mode
    #: vault whose store another root holds.
    STORE = "store"
    #: Refuses a store-mode vault for good, for the reason that its declaration gives, and names what to do instead.
    RETIRED = "retired"


@dataclass(frozen=True)
class Declaration:
    access: VaultAccess
    #: What the owner of a store-mode vault does instead, in a sentence that the refusal repeats. ``PAGES`` and ``RETIRED`` only.
    remedy: str = ""
    #: ``RETIRED`` only: why the command never runs on a store-mode vault, as the clause after "because".
    reason: str = ""
    #: ``STORE`` only: the command reads collection ownership, which needs the writer-lease environment.
    lease: bool = False
    #: ``NONE`` and ``SELF_FENCED`` only: the handler reads or writes the vault's managed pages, projections or
    #: companions and binds no layout itself, so ``refuse_unread_layout`` refuses it when the binding failed. A
    #: handler that binds through ``require`` or the registry path refuses a layout it cannot read there.
    reads_pages: bool = False


_NONE = Declaration(VaultAccess.NONE)
_NONE_READS_PAGES = Declaration(VaultAccess.NONE, reads_pages=True)
_SELF_FENCED = Declaration(VaultAccess.SELF_FENCED)
_SELF_FENCED_READS_PAGES = Declaration(VaultAccess.SELF_FENCED, reads_pages=True)
_STORE = Declaration(VaultAccess.STORE)
_STORE_WITH_LEASE = Declaration(VaultAccess.STORE, lease=True)
_ROLLBACK = "Run `evermatter store-mode rollback` to return the pages to files, then run this command again."


#: The reason of a command whose job the service does on a store-mode vault.
_SERVICE_DOES_IT = "the service does its job there"


def _retired(remedy: str, reason: str = _SERVICE_DOES_IT) -> Declaration:
    """A command that never runs on a store-mode vault. Its refusal gives ``reason`` and names ``remedy``.

    The reason is per entry because the refusal must say truthfully why: only an entry whose job the service does
    says that the service does it (design D15, step 1, item 5).
    """
    return Declaration(VaultAccess.RETIRED, remedy, reason=reason)


_GOVERNANCE_SCHEMA_KEPT = _retired(
    "Run `evermatter governance-schema status` to see the schema the vault holds.",
    "store mode keeps no governance catalog, so no governance migration applies to it",
)


# A family of subcommands declares each one as "<command> <subcommand>". The key is the CLI's own parser name.
# nosemgrep: ep-word-set -- This CLI's own parser registers these subcommand names.
ACCESS: dict[str, Declaration] = {
    # Scans the vault and refreshes its schema and pack selection through the offline store writer.
    "setup": _STORE_WITH_LEASE,
    # Creates a vault or overlays its scaffold through the store as the offline owner.
    "init": _STORE_WITH_LEASE,
    # Deletes the superseded schema copy from the vault's note namespace; a store-mode vault commits the deletion
    # to the store as the offline owner (`init._reclaim_in_store`).
    "reclaim-schema": _STORE,
    # Writes skill folders into client configuration, never into a vault.
    "install-skill": _NONE,
    # With --vault it reads the vault's real project-keys page from the store, and in store mode it refuses an output
    # folder that the store owns; without --vault it reads no vault.
    "package-skills": _STORE,
    # Scans the vault's top-level folders and writes its access file, which the vault keeps on disk.
    "personalize": _STORE_WITH_LEASE,
    "install-hook": _NONE,
    # With --vault it runs doctor, find, get and audit on that vault; without, on a bundled sample.
    "demo": _retired("Run `evermatter ask_memory QUERY` or `evermatter read_memory PAGE` to read from the store."),
    # Prints a URL.
    "studio": _NONE,
    # The terminal UI backend calls require_servable when it starts its runtime. It counts and warms the vault's pages.
    "tui": _SELF_FENCED_READS_PAGES,
    # Reports; it names store mode itself and stays reachable where a vault is refused.
    "doctor": _NONE,
    "install-info": _NONE,
    # Session administration, client attachment and link saves name no vault: they talk to a service.
    "auth": _NONE,
    "attach": _NONE,
    "save": _NONE,
    # Reports resource posture and the store's own mode record.
    "status": _NONE,
    # With --vault it warms the vault's lexical caches, which are file-mode projections.
    "warm": _retired("Run `evermatter` to start the service. It reads the store's rows directly."),
    # Renames machine-local state folders; it reads no vault page and leaves the vault where it is.
    "move-state": _NONE,
    # Per-machine settings.
    "mode": _NONE,
    "dreamer": _NONE,
    "save-core": _NONE,
    "prominence": _NONE,
    # Writes sidecar companions and indexes beside the vault's media files.
    "backfill-media": _retired(
        "Call `manage_memory` with operation `media.process` and no path to process governed media."
    ),
    # Builds the file-mode vector index from the vault's Markdown.
    "index": _retired("Run `evermatter` to start the service. It embeds the store's pages itself."),
    # The voice-profile store is per-machine state.
    "enroll-speaker": _NONE,
    # Writes the face store in the state directory and reads pictures through the media store, never a page. The
    # media store confines each picture to the managed root, so it reads through the vault's layout.
    "faces": _NONE_READS_PAGES,
    # Writes the voice-print store in the state directory; `answer` is an alias over the registry command
    # `manage_voice_prints`, which binds the layout and checks store admission on the registry path.
    "voice-prints": _NONE,
    # An alias over the registry command `manage_packs`, which binds the layout and checks store admission on the registry path.
    "pack": _NONE,
    "list-speakers": _NONE,
    "remove-speaker": _NONE,
    "trace": _NONE,
    "logs": _NONE,
    # The store route: `lease` and `store-mode` are the commands that act on a store-mode vault.
    "lease": _NONE,
    "store-mode status": _NONE,
    # They move the pages between the files and the store.
    "store-mode migrate": _NONE_READS_PAGES,
    "store-mode rollback": _NONE_READS_PAGES,
    # Decides a store claim, and reads no page.
    "store-mode release": _NONE,
    # Its plan reads the layout through `layout.inspect` and reports it.
    "store-mode relayout": _NONE,
    # Lists, shows and dismisses saves in the machine-local write-intake store, not pages.
    "intake": _NONE,
    # Reads the governance store and its custody, not pages.
    "governance-schema status": _NONE,
    # Walks the vault's Markdown to build the catalogue of governance schema 4. Store mode admits no such catalog
    # (design D8), so the migration has no job on a store-mode vault.
    "governance-schema plan-migration": _GOVERNANCE_SCHEMA_KEPT,
    "governance-schema stage-migration": _GOVERNANCE_SCHEMA_KEPT,
    "governance-schema commit-migration": _GOVERNANCE_SCHEMA_KEPT,
    # Restore and downmigrate rewrite the governance store from its own backup, not from pages.
    "governance-schema restore-migration-backup": _NONE,
    "governance-schema downmigrate": _NONE,
    # The census reads the store's graph rows in store mode, as the service does.
    "relations": _STORE_WITH_LEASE,
    # `collections` is one parser whose subcommands differ in what they touch, so each declares its own access.
    "collections backup": _NONE,
    "collections adopt-local": _retired(
        "Call `inspect_memory` with operation `maintenance.adopt_local` to preview recovery. "
        "Call `manage_memory` with the same operation to apply it.",
    ),
    "collections create": _retired("Call `manage_memory` with operation `records.create` to create the collection."),
    # It turns a vault's summary collections off. No service route does that on a store-mode vault yet, and a store
    # route is later work, so it names the full rollback.
    "collections rollback": _retired(
        _ROLLBACK, "no store-mode route turns a vault's summary collections off yet"
    ),
    # The service imports a file collection into a store-mode vault's collection store itself.
    "collections migrate": _retired(
        f"Call `inspect_memory` with operation `{IMPORT_OPERATION}` to preview the import. "
        "Call `manage_memory` with the same operation, the preview's plan_id and a why to apply it.",
    ),
    # It reads the collections' pages to export them.
    "collections export": _SELF_FENCED_READS_PAGES,
    # It converts collections inside the live store; a plan that needs the migration step blocks itself in store mode
    # (`collection_store.cutover`), before it changes anything.
    "collections cutover": _STORE_WITH_LEASE,
    # Rewrites the project registry, a page of the vault; the service does the same edit on a store-mode vault.
    "project bind": _retired(
        "Call `manage_memory` with operation `schema.bind_project`, `project` and `target`, the repository's remote URL "
        "or the folder's absolute path. Call `inspect_memory` with operation `schema.preview_binding` to preview it."
    ),
    "project unbind": _retired(
        "Call `manage_memory` with operation `schema.unbind_project` and `target`, the repository's remote URL "
        "or the folder's absolute path."
    ),
    # Copies a folder into the vault's import folder, which lies outside the Knowledge Base and so outside the store.
    "import": _STORE,
    # The backup copies the vault's files and staged state to a repository, and restore writes a separate
    # directory; none answers a question from the files, so a store-mode vault changes nothing for them.
    "backup status": _NONE,
    # Its sampled restore compares the snapshot with the vault's notes under the managed root.
    "backup run": _NONE_READS_PAGES,
    "backup restore": _NONE,
    # The Cloud backup Job copies the cell volume. Its vault check follows the store's mode, and it reads companions
    # only through the cell-media-* commands below.
    "cell-backup": _SELF_FENCED,
    # Replaces the vault and the store's state together, so a store-mode cell must stay restorable.
    "cell-restore": _NONE,
    # The cloud client talks to the cloud service and reads no local vault.
    "cloud": _NONE,
    # The cell jobs. An import replaces the vault with the archive's files and releases a proven store claim
    # through the store; the vault stays in file mode until the cell's next admitted upgrade hold.
    "cell-import": _STORE,
    # An export drains the store's queued projections under the export lease, then copies the files.
    "cell-export": _STORE_WITH_LEASE,
    # Creates the vault when absent, and migrates or rolls back only on the upgrade hold's key.
    "cell-init": _STORE,
    # Writes a store marker outside the vault and ledger rows beside it; it reads no page, projection or index.
    "media-replicas": _NONE,
    # Reads one machine-local record line, which the drain writes in either mode; it reads no page.
    "cell-media-census": _NONE,
    # Reads one machine-local record line, which the media worker writes in either mode; it reads no page.
    "cell-media-storage": _NONE,
    # Reads the companions' media references, from the store's pages in store mode, through the read-only opener.
    "cell-media-manifest": _STORE,
    # Takes a snapshot and a manifest path, never a vault: it reads manifests and asks the media edge.
    "cell-media-collect": _NONE,
    # Writes one kept copy in the cell's machine-local state, from a backup snapshot; it mounts and reads no vault.
    "cell-original-offer": _NONE,
    # Reads a copy of the state that it makes itself on a scratch volume, binds the layout of that vault and writes none.
    "cell-remove": _NONE,
    # An alias of the registry command `activate_context`, whose path binds the layout and refuses one it cannot read.
    "activate": _SELF_FENCED,
}


class StoreFenceRefusal(RuntimeError):
    """The refusal that a CLI subcommand gives a vault it must not touch, with its code and reason."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def require(command: str, vault_root: Path) -> None:
    """Check the vault of a subcommand that serves or refuses pages, and name what to do instead of a refusal.

    ``command`` is the declared name, and an undeclared one raises ``KeyError``. A subcommand that creates its
    vault passes because a missing vault is in file mode. A ``PAGES`` or ``RETIRED`` command refuses when the
    vault already uses the store, and the message names the rollback or service tool the owner can use. A
    ``STORE`` command serves a store-mode vault itself, once this root's store claim stands. Every one of the three
    refuses a file-mode vault when another root holds the store, and an unreadable manifest in one line, because an
    unknown mode must never pass for file mode. A command that goes on binds the vault's layout, and refuses in one
    line when the layout cannot be read, because an unknown layout must never pass for `nested`.
    """
    declared = ACCESS[command]
    if declared.access not in (VaultAccess.PAGES, VaultAccess.RETIRED, VaultAccess.STORE):
        return
    from .. import state_migration
    from ..collection_store.connection import CollectionStoreError
    from . import availability, mode

    try:
        in_store_mode = mode.store_mode_active(vault_root)
        if not in_store_mode:
            availability.require_servable(vault_root)
        elif declared.access is VaultAccess.STORE:
            if declared.lease:
                # Collection ownership needs the lease manager, so a terminal without the environment gets this line
                # that names what to set, not an unavailable error from deep in the read.
                availability.require_supported_lease()
            # Otherwise only the claim, not the lease environment: `import` and `package-skills` read nothing that
            # the lease guards, so a terminal without it must still run them. A displaced root would serve another
            # root's pages.
            availability.require_claim_standing(vault_root)
    except CollectionStoreError as refused:
        raise StoreFenceRefusal(refused.code, refused.reason) from None
    except state_migration.StateMigrationManifestError as unreadable:
        raise StoreFenceRefusal(unreadable.code, str(unreadable)) from None
    if not in_store_mode or declared.access is VaultAccess.STORE:
        bind_layout(command, vault_root)
        return
    if declared.access is VaultAccess.RETIRED:
        raise StoreFenceRefusal(
            REFUSED,
            f"`evermatter {command}` does not run on a vault that keeps its pages in the collection store, "
            f"because {declared.reason}. {declared.remedy}",
        )
    raise StoreFenceRefusal(
        REFUSED,
        f"`evermatter {command}` works on pages, projections or file-mode indexes outside the service, "
        f"and this vault keeps its pages in the collection store. {declared.remedy}",
    )


def bind_layout(command: str, vault_root: Path) -> None:
    """Bind the layout of the vault that `command` works on, or refuse in one line.

    ``require`` calls it for a ``PAGES``, ``RETIRED`` or ``STORE`` command that goes on, because the binding that
    ``evermatter.__main__`` attempts first leaves a failure to the command, and the command would read a `root` vault as
    `nested`.
    """
    from .. import layout

    try:
        layout.bind(vault_root)
    except Exception as failure:  # noqa: BLE001 - the store's read errors are open-ended, and none may pass for `nested`
        raise _layout_refusal(command, failure) from None


def refuse_unread_layout(argv: Sequence[str], failure: Exception) -> None:
    """Refuse the subcommand that `argv` runs when it declares ``reads_pages``: its vault's layout failed with `failure`.

    ``evermatter.__main__`` calls it before the subcommand runs, when the binding of the vault that ``--vault`` or
    ``EVERMATTER_VAULT_PATH`` names has failed. Every other subcommand runs and reports the vault itself.
    """
    # A family's parser takes its subcommand as its first argument, so the declared name is the first two arguments.
    name = argv[0] if argv[0] in ACCESS else " ".join(argv[:2])
    declared = ACCESS.get(name)
    if declared is not None and declared.reads_pages:
        raise _layout_refusal(name, failure)


def _layout_refusal(command: str, failure: Exception) -> StoreFenceRefusal:
    """The one-line refusal for a layout that could not be read, with the failure's own code and reason where it has them.

    A layout error names its fix, a busy store names a retry, and the manifest and the store name their own failure,
    as ``require`` reports them. Any other failed read is open-ended.
    """
    from .. import layout_report, state_migration
    from ..cli_ops import OpError
    from ..collection_store.connection import CollectionStoreError

    if isinstance(failure, OpError):
        return StoreFenceRefusal(failure.code, f"{failure.message} {failure.remediation}")
    if isinstance(failure, CollectionStoreError):
        return StoreFenceRefusal(failure.code, failure.reason)
    if isinstance(failure, state_migration.StateMigrationManifestError):
        return StoreFenceRefusal(failure.code, str(failure))
    code = str(getattr(failure, "code", None) or type(failure).__name__)
    return StoreFenceRefusal(
        code,
        f"`evermatter {command}` did not run: the layout of this vault could not be read ({code}). "
        + layout_report.unknown_remedy(failure, code, retry=f"Run `evermatter {command}` again"),
    )
