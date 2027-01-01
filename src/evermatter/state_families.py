"""The machine-local files that the reserved-path registry does not name, and whether each can be built again.

OpenSpec remove-item-from-cloud-cell. A cell's state can move to a fresh place only when every file of it is known.
`reserved_paths` names the families that the vault and its state folder share, and it also reserves those names inside
the vault and decides what a personal backup stages. A family here does neither: its name stays free for a folder of the
owner's, and no backup changes. It answers one question for a carry (`cell_remove_carry`): is the file carried, left
behind, or does it stop the carry?

`why` names the code that shows the answer. A family is marked as rebuildable only when its code says so. Everything
else is carried. A file that neither registry names stops the carry until its owner registers it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase

from . import reserved_paths
from .reserved_paths import StatePlacement


class Tree(StrEnum):
    """The folders that hold one account on a cell."""

    VAULT = "vault"
    #: The vault's machine-local state folder (`state_paths.vault_state_dir`).
    STATE = "state"
    #: The home of the account that runs the service, without the state folder inside it.
    HOST = "host"
    #: The records of cell-init beside the vault (`cell_store.record_path`).
    INIT = "init"


class Fate(StrEnum):
    """What a carry does with one file."""

    CARRIED = "carried"
    LEFT = "left"
    STOPS = "stops"


@dataclass(frozen=True, slots=True)
class StateFamily:
    """Files that one module writes, by their names below a tree."""

    id: str
    owner: str
    tree: Tree
    #: `*` stands for any characters, and a name that ends with `/` covers the whole folder.
    names: tuple[str, ...]
    rebuildable: bool
    why: str
    #: A whole older store. Nobody knows here what it holds, so the carry stops until the operator has retired it.
    stops: bool = False
    #: The two traits of `reserved_paths.InternalStateDescriptor` that the removal of an item reads.
    answers: bool = False
    about_one: bool = False
    #: The databases that the service keeps inside a folder of this family. Any other file there is a plain file.
    databases: tuple[str, ...] = ()

    def covers(self, tree: Tree, name: str) -> bool:
        return self.tree is tree and any(
            fnmatchcase(name, known + "*" if known.endswith("/") else known) for known in self.names
        )


SQLITE_COMPANIONS = ("-wal", "-shm", "-journal")


def database_name(name: str) -> str:
    """The SQLite file that a companion belongs to, or the name itself."""
    for suffix in SQLITE_COMPANIONS:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


#: How the name of a database of the service ends. The name alone decides nothing: a registry must declare it.
_DATABASE_ENDINGS = (".sqlite", ".db")


def _built_again(family: str, owner: str, why: str, *names: str, tree: Tree = Tree.STATE) -> StateFamily:
    return StateFamily(family, owner, tree, names, True, why)


def _kept(
    family: str, owner: str, why: str, *names: str, tree: Tree = Tree.STATE, answers: bool = False, about_one: bool = False,
    databases: tuple[str, ...] = (),
) -> StateFamily:
    return StateFamily(family, owner, tree, names, False, why, answers=answers, about_one=about_one, databases=databases)


def _stops(family: str, owner: str, why: str, *names: str) -> StateFamily:
    return StateFamily(family, owner, Tree.STATE, names, False, why, stops=True)


_FAMILIES: tuple[StateFamily, ...] = (
    # ------------------------------------------------------------------------------ whole older stores: the carry stops
    _stops("store-exported", "collection_store.export", "a return to file mode put the whole store aside",
           "collections.sqlite.exported-*", "collections-derived.sqlite.exported-*"),
    _stops("store-superseded", "collection_store.takeover", "a takeover put the whole store aside",
           "collections.sqlite.superseded-*"),
    _stops("store-foreign", "collection_store.replica", "a replica whose history differs was put aside", ".foreign-*"),
    _stops("store-migration", "vault_store.migrate", "a store migration stopped and left its copy of the store",
           ".exomem-vault-store-migration-*", ".exomem-collection-migration-*"),
    _stops("store-copy", "operator", "a copy of the store that no code makes", "collections.sqlite.*"),
    # ------------------------------------------------------------------------------------- derived from what is carried
    _built_again("working-set", "working_set_index",
                 "its module: every row is derived from the vault, and deleting the file costs a rebuild",
                 ".working-set.sqlite"),
    _built_again("context-catalogue", "context_catalogue", "its module: disposable and rebuildable from the vault alone",
                 ".context-catalogue.sqlite"),
    _built_again("dataset-values", "dataset_values",
                 "its module: dropping the sidecar changes cost, never an answer", ".dataset-values.sqlite"),
    _built_again("entity-evidence", "entity_evidence",
                 "its module: a derived read-through file, exact at the next sweep", ".entity-evidence.sqlite"),
    _built_again("artifact-roles", "artifact_role_state",
                 "its module: derived support, and reconcile discovers the whole corpus", ".artifact-role-state.sqlite"),
    _built_again("dreamer", "dreamer_store",
                 "its module: deleting the file costs a reseed, and every decision is in the review state",
                 "dreamer.sqlite"),
    _built_again("sensed-projection", "sensed_model",
                 "its module: deleting the file costs a reprojection from the readings", "sensing/projection.sqlite"),
    _built_again("due-coverage", "due_state_queue",
                 "it says how far the projection of due items got, and that projection is built again",
                 ".due-state-covered.json"),
    _built_again("fixity-table", "original_fixity",
                 "its module: a lost table costs verification times, and the next walk rebuilds it",
                 "original-fixity/fixity.sqlite"),
    _built_again("relocate-preparations", "relocate", "a cache of work that the same call can redo", "relocate-preparations/"),
    _built_again("name-drift-refusals", "name_drift",
                 "losing the file costs one refused preparation for each page, which records the refusal again",
                 "name-drift-refusals.json"),
    _built_again("speech-progress", "onnx_asr_runtime",
                 "a partial transcript of a file that is carried; the job transcribes it again", "media-progress/"),
    _built_again("video-captions", "video_research", "its module: bounded, disposable state", "video-captions/"),
    _built_again("public-page-replies", "public_pages",
                 "its module: kept replies are rebuildable state that lives for hours", "public-page-replies/"),
    _built_again("save-audit-scratch", "save_audit", "the copy of the store that one check reads", "save-audit/scratch-*"),
    _built_again("image-view", "image_view", "the spool of one reply", "image-view/"),
    _built_again("listing-probe", "listing_cache", "the scratch folder of a filesystem probe", "listing-probe/"),
    _built_again("collection-preflight", "collection_store.preflight",
                 "the scratch folder of a preflight, which makes it again", "collections-preflight-*"),
    _built_again("relation-census", "relation_census", "a sample that the command draws again from its seed",
                 "relation-census/"),
    _built_again("media-storage-record", "media_storage_record", "the cell counts and writes the whole record again",
                 ".media-storage-record"),
    _built_again("backup-work", "vault_backup", "the next backup makes its stage, its sample and its cache again",
                 "vault-backup/exomem-state-stage/", "vault-backup/sample-*", "vault-backup/restic-cache/"),
    _built_again("host-locks", "writer_lease", "lock files and lock databases, which the service makes again",
                 "*.lock", ".cache/exomem/mutation-locks/", ".cache/exomem/idempotency-owners/",
                 ".cache/exomem/writer-grant-*.db", tree=Tree.HOST),
    # ------------------------------------------------------------------ records that no rebuild can give back: carried
    _kept("learned-order", "working_set_heat", "its module: which pages were used is kept as events and never derived again",
          ".working-set-heat.sqlite"),
    _kept("sensing-readings", "sensing_ledger", "its module: a durable ledger, and no row is ever removed",
          "sensing/readings.sqlite"),
    _kept("sensing-worker", "sensor_worker", "what the worker has spent and what it was admitted to do", "sensing/*.json"),
    _kept("original-kept-copies", "original_fixity",
          "the bytes of a damaged or offered original, which can be the last copy", "original-fixity/*.kept"),
    _kept("kept-files", "write_intake_pins", "the files of accepted saves that are not finished", "kept-files/"),
    _kept("uploads", "held_uploads", "files that a person sent and that no save has used yet",
          "held-uploads/", "upload-sessions/", "source-upload-sessions/", "upload-handoffs/",
          "source-upload-handoffs/", "upload-status/"),
    _kept("upload-credit", "media_capacity", "the room that open uploads were promised", "upload-commit-credit.sqlite"),
    _kept("link-fetches", "link_acquisition", "the jobs of saved links and what they have fetched so far",
          "link-acquisition/", "link-acquisition-staging/", "link-comments/", about_one=True),
    _kept("imports", "import_stage", "what each import has read and filed, so that it files nothing twice",
          "cloud-imports/", "local-imports/", "cloud-import-walks/", "import-expansion/", "import-filing/",
          "collection-import-finish.json"),
    _kept("save-journals", "save_audit",
          "the request of each recent save and the earlier text of its pages, which puts a wrong save right", "save-core/",
          answers=True),
    _kept("held-exports", "vault_store.held",
          "a person's own edit, written here before the stored page won; no other copy exists", "held-exports/"),
    _kept("rename-records", "rename_journal", "renames that are not committed yet, each named by its file",
          "import-renames/", "outside-renames/", databases=("outside-renames/pending.sqlite",)),
    _kept("pointer-writes", "pointer_write", "the proof of each link change, which a repeated call reads",
          "pointer-writes/", "pointer-write-operations/"),
    _kept("identity-rewrite", "identity_rewrite", "the undo of an identity rewrite reads this record alone",
          "identity-rewrite.jsonl"),
    _kept("original-repair", "markdown_original_repair", "the record of each repaired original, kept for its undo",
          "markdown-original-repair.jsonl"),
    _kept("connected-sources", "source_runs", "the run state of each connection and the items that it kept once",
          "connected-sources/"),
    _kept("owner-settings", "owner_state_files", "settings that the owner chose; nothing else records them",
          "prominence-preferences/", "reporting-detail/", "time-zone/"),
    _kept("media-store", "originals", "the settings of the media store", "media-store.json"),
    _kept("media-drain", "media_drain_record", "the census of a drain with its time; the code names no way to make it again",
          ".media-drain-record"),
    _kept("sign-in-sessions", "vault_portability",
          "sign-in sessions, which an archive leaves out; the code names no way to make them again",
          "hosted-security.sqlite"),
    _kept("vocabulary-authority", "vocabulary_authority",
          "its module: durable authority state and the owner's decisions",
          "*.vocabulary-authority.sqlite", "*.vocabulary-authority.activation.json"),
    _kept("records-asked", "records_disposition", "a question that was asked once is not asked again", "records-asked.json"),
    _kept("client-copies", "client_tool_lists", "what each connected app was last given; only that moment could tell",
          "client-skill-copies/", "client-tool-lists/"),
    _kept("public-page-spending", "public_pages", "what paid reads have cost this month", "public-page-spending/",
          databases=("public-page-spending/credits.sqlite",)),
    _kept("audit-counts", "audit_counts", "dated counts; an earlier day cannot be counted again", "audit-counts.json"),
    _kept("save-audit", "save_audit", "what each check of the saves found, and what the owner has closed", "save-audit/"),
    _kept("restore-throughput", "restore_throughput", "how fast originals came back; an earlier restore is not timed again",
          ".media-restore-throughput"),
    _kept("retirement-generation", "source_custody", "a counter that must never go back", ".source-retirement-generation"),
    _kept("state-migration", "state_migration", "which files were moved out of the vault, and what reads them",
          ".state-migration.json"),
    _kept("metrics", "metrics", "counters; the code names no way to make them again", "metrics-snapshot.json"),
    _kept("backup-record", "vault_backup", "the dates and results of backups", "vault-backup/*.json"),
    _kept("saved-replies", "writer_lease", "the answers kept for a repeated request; an old request is not run again",
          ".cache/exomem/idempotency-*.sqlite", tree=Tree.HOST, answers=True),
    _kept("commit-generations", "writer_lease", "counters that every process compares, and that must never go back",
          ".cache/exomem/commit-generations/", ".cache/exomem/reserved-identity-generations/", tree=Tree.HOST),
    _kept("host-metrics", "metrics", "counters; the code names no way to make them again",
          ".cache/exomem/metrics-snapshot.json", tree=Tree.HOST),
    _kept("host-custody", "governance.authorization_custody",
          "the account's sign-in and sharing authority, with the vocabulary decisions beside it",
          ".local/state/*/standalone-host-control-v1/", tree=Tree.HOST,
          databases=(".local/state/*/standalone-host-control-v1/*.sqlite",)),
    _kept("cell-traffic", "cell_traffic", "requests for each past hour; an earlier hour cannot be counted again",
          ".local/state/*/state/cell-traffic.json", tree=Tree.HOST),
    _kept("cell-store-record", "cell_store", "what cell-init did to the store, so that it does it once",
          "store-record.json", "store-creation.json", tree=Tree.INIT),
    # It comes last: in a folder that holds files of a person, a name like this one can be theirs.
    _built_again("locks", "filelock", "a lock file is empty, and the program that takes the lock makes it again", "*.lock"),
)


def families() -> tuple[StateFamily, ...]:
    """Every family that only a carry knows, in the order in which a name is looked up."""
    return _FAMILIES


def family_of(tree: Tree, name: str) -> StateFamily | None:
    """The first family here that covers a file."""
    found = database_name(name)
    return next((family for family in _FAMILIES if family.covers(tree, found)), None)


def is_database(tree: Tree, name: str) -> bool:
    """Whether a registry declares a file as a database that the service writes, so that a copy takes it row by row.

    Every other file is copied byte for byte, whatever its first bytes are: a person can send a SQLite file, and it can
    have any name. A folder of files declares its own databases one by one (`StateFamily.databases`).
    """
    descriptor = _descriptor(tree, name)
    if descriptor is not None:
        return name.casefold() in descriptor.exact and name.casefold().endswith(_DATABASE_ENDINGS)
    family = family_of(tree, name)
    return family is not None and any(
        fnmatchcase(name, known) for known in (*family.names, *family.databases) if known.endswith(_DATABASE_ENDINGS)
    )


def _descriptor(tree: Tree, name: str) -> reserved_paths.InternalStateDescriptor | None:
    """The family that the reserved-path registry names for a file."""
    descriptor_id = reserved_paths.classify_logical(name).descriptor_id if tree in (Tree.VAULT, Tree.STATE) else None
    return None if descriptor_id is None else next(
        each for each in reserved_paths.internal_state_registry() if each.id == descriptor_id)


def holds_answers(tree: Tree, name: str) -> bool:
    """Whether a file keeps what a reply once gave, so that the removal of an item takes it out without a question."""
    family = family_of(tree, name) or _descriptor(tree, name)
    return family is not None and family.answers


def is_about_one(tree: Tree, name: str) -> bool:
    """Whether each entry of a file is about one page, so that it goes when that page is removed for good."""
    family = family_of(tree, name) or _descriptor(tree, name)
    return family is not None and family.about_one


def _reserved_fate(tree: Tree, name: str) -> Fate | None:
    """What the reserved-path registry says of a file, None when it names no family for it."""
    descriptor = _descriptor(tree, name)
    if descriptor is None:
        return None
    if descriptor.placement is StatePlacement.TARGET_ADJACENT:
        return Fate.LEFT
    if descriptor.placement is StatePlacement.VAULT_CANONICAL or not descriptor.rebuildable:
        return Fate.CARRIED
    # A leftover inside the vault has the vault's own folder before its name.
    found = "/" + database_name(name).casefold()
    return Fate.CARRIED if any(found.endswith("/" + kept) for kept in descriptor.kept) else Fate.LEFT


def fate(tree: Tree, name: str) -> Fate | None:
    """What a carry does with a file. None for a file that no registry names.

    An ordinary file of the vault belongs to the owner, so it is carried. An in-vault leftover of a family that lives
    in the state folder follows that family.
    """
    own = family_of(tree, name)
    if own is not None and own.stops:
        return Fate.STOPS
    reserved = _reserved_fate(tree, name)
    if reserved is not None:
        return reserved
    if own is not None:
        return Fate.LEFT if own.rebuildable else Fate.CARRIED
    return Fate.CARRIED if tree is Tree.VAULT else None
