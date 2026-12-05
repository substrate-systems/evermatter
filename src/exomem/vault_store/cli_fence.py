"""Which CLI subcommands touch a vault's pages, and the refusal that a store-mode vault gives them (OpenSpec make-vault-store-canonical, task 3.1).

The registry path checks store admission in ``product_invoke`` (``availability.require_servable``). The
subcommands that ``exomem.__main__`` dispatches before that path read or write pages, projections or
file-mode indexes themselves, so a store-mode vault would answer them from the Markdown that the store
replaced. Each subcommand declares here what it touches, and each declared handler calls ``require`` with the
vault it resolved, at the point where it resolves it. The declaration lives here, not in ``__main__``, because
the handlers that resolve a vault sit in other modules, and the lean ``cell-media-*`` routes must not load the CLI.

A ``STORE`` entry serves a store-mode vault itself. A ``RETIRED`` entry refuses one for good, because the
service has its own route for the job. A ``PAGES`` entry is unfinished: it refuses a store-mode vault because the
command works outside the service, and another task of the change owns its store route. A refusing entry names
the command or tool the owner can use.

A command that ``require`` lets go on also binds the vault's layout there, so that no command that works on pages
reads a `root` vault as `nested` after the binding that ``exomem.__main__`` attempts first has failed.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from pathlib import Path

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
    #: Refuses a store-mode vault for good: the service has its own route for the job, which the remedy names.
    RETIRED = "retired"


@dataclass(frozen=True)
class Declaration:
    access: VaultAccess
    #: What the owner of a store-mode vault does instead, in a sentence that the refusal repeats. ``PAGES`` and ``RETIRED`` only.
    remedy: str = ""
    #: ``STORE`` only: the command reads collection ownership, which needs the writer-lease environment.
    lease: bool = False


_NONE = Declaration(VaultAccess.NONE)
_SELF_FENCED = Declaration(VaultAccess.SELF_FENCED)
_STORE = Declaration(VaultAccess.STORE)
_STORE_WITH_LEASE = Declaration(VaultAccess.STORE, lease=True)
_ROLLBACK = "Run `evermatter store-mode rollback` to return the pages to files, then run this command again."


def _pages(remedy: str = _ROLLBACK) -> Declaration:
    """A command that works on pages outside the service. Without a service tool for its job, the owner rolls back."""
    return Declaration(VaultAccess.PAGES, remedy)


def _retired(remedy: str) -> Declaration:
    """A command whose job the service does on a store-mode vault, so the command never runs there."""
    return Declaration(VaultAccess.RETIRED, remedy)


# A family of subcommands declares each one as "<command> <subcommand>". The key is the CLI's own parser name.
# nosemgrep: ep-word-set -- This CLI's own parser registers these subcommand names.
ACCESS: dict[str, Declaration] = {
    # Scans the vault, scaffolds the managed root and refreshes its shipped schema files.
    "setup": _pages(),
    # Writes the scaffold into the vault.
    "init": _pages(),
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
    # The terminal UI backend calls require_servable when it starts its runtime.
    "tui": _SELF_FENCED,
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
    # Per-machine settings.
    "mode": _NONE,
    "dreamer": _NONE,
    "prominence": _NONE,
    # Writes sidecar companions and indexes beside the vault's media files.
    "backfill-media": _retired(
        "Call `manage_memory` with operation `media.process` and no path to process governed media."
    ),
    # Builds the file-mode vector index from the vault's Markdown.
    "index": _retired("Run `evermatter` to start the service. It embeds the store's pages itself."),
    # The voice-profile store is per-machine state.
    "enroll-speaker": _NONE,
    # Writes the face store in the state directory and reads pictures through the media store, never a page.
    "faces": _NONE,
    "list-speakers": _NONE,
    "remove-speaker": _NONE,
    "trace": _NONE,
    "logs": _NONE,
    # The store route: `lease` and `store-mode` are the commands that act on a store-mode vault.
    "lease": _NONE,
    "store-mode": _NONE,
    # Lists, shows and dismisses saves in the machine-local write-intake store, not pages.
    "intake": _NONE,
    # Reads the governance store and its custody, not pages.
    "governance-schema status": _NONE,
    # Walks the vault's Markdown to build the catalogue that the target holds.
    "governance-schema plan-migration": _pages(),
    "governance-schema stage-migration": _pages(),
    "governance-schema commit-migration": _pages(),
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
    "collections rollback": _pages(),
    "collections migrate": _pages(),
    "collections export": _SELF_FENCED,
    # It converts collections inside the live store; a plan that needs the migration step blocks itself in store mode
    # (`collection_store.cutover`), before it changes anything.
    "collections cutover": _STORE_WITH_LEASE,
    # Copies a folder into the vault's import folder, which lies outside the Knowledge Base and so outside the store.
    "import": _STORE,
    # The backup copies the vault's files and staged state to a repository, and restore writes a separate
    # directory; none answers a question from the files, so a store-mode vault changes nothing for them.
    "backup status": _NONE,
    "backup run": _NONE,
    "backup restore": _NONE,
    # The Cloud backup Job copies the cell volume. Its vault check follows the store's mode, and it reads companions
    # only through the cell-media-* commands below.
    "cell-backup": _SELF_FENCED,
    # Replaces the vault and the store's state together, so a store-mode cell must stay restorable.
    "cell-restore": _NONE,
    # The cloud client talks to the cloud service and reads no local vault.
    "cloud": _NONE,
    # The cell jobs: imports into and exports from the vault, and creates it when absent.
    "cell-import": _pages(),
    "cell-export": _pages(),
    "cell-init": _pages(),
    # Writes a store marker outside the vault and ledger rows beside it; it reads no page, projection or index.
    "media-replicas": _NONE,
    # Reads the cell's media drain record, which the file-mode drain wrote.
    "cell-media-census": _pages(),
    # Reads the cell's media storage record, which the file-mode worker wrote.
    "cell-media-storage": _pages(),
    # Reads the vault's companions for the media references that they hold.
    "cell-media-manifest": _pages(),
    # Takes a snapshot and a manifest path, never a vault: it reads manifests and asks the media edge.
    "cell-media-collect": _NONE,
    # An alias of the registry command `activate_context`.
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
                from .. import writer_lease

                availability.require_supported_lease(writer_lease.LeaseConfig.from_env())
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
            f"because the service does its job there. {declared.remedy}",
        )
    raise StoreFenceRefusal(
        REFUSED,
        f"`evermatter {command}` works on pages, projections or file-mode indexes outside the service, "
        f"and this vault keeps its pages in the collection store. {declared.remedy}",
    )


def bind_layout(command: str, vault_root: Path) -> None:
    """Bind the layout of the vault that `command` works on, or refuse in one line.

    `exomem.__main__` binds the `--vault` vault before any command runs and leaves a failure to the command, so that
    status and doctor still report it. A command that works on pages and went on unbound would read a `root` vault
    as `nested`. A layout error names its fix and a busy store names a retry; any other failed read is open-ended.
    """
    from .. import layout
    from ..cli_ops import OpError

    try:
        layout.bind(vault_root)
    except OpError as error:
        raise StoreFenceRefusal(error.code, f"{error.message} {error.remediation}") from None
    except Exception as error:  # noqa: BLE001 - the store's read errors are open-ended, and none may pass for `nested`
        code = str(getattr(error, "code", None) or type(error).__name__)
        raise StoreFenceRefusal(
            code,
            f"`evermatter {command}` did not run: the layout of this vault could not be read ({code}). "
            f"Run it again. If {code} comes back, run `evermatter doctor`, which reports the vault's layout.",
        ) from None
