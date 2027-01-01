"""Which state files can hold a Source's content, and how the removal of a Source clears each one.

OpenSpec remove-saved-source, D6. The store and the sidecars have a registry for their tables (`store_guard`,
`sidecar_registry`). This one covers every other file that Evermatter writes: the files of a vault's state folder with
the tables of each SQLite file there, the folder that the service keeps for all its vaults, the log folder, and the
temporary files of a job that was killed. A key is a path below the folder; `*` stands for any characters, and a key
that ends with `/` covers the whole folder. The first key that fits decides.

`tests/test_removal_places.py` walks a used vault and fails on a file or a table that has no entry.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from fnmatch import fnmatchcase
from pathlib import Path

from .. import held_fs
from . import places, sidecar_registry, store_guard
from .places import NO_PAGE, SQLITE, Database, Empty, Files, Kept, Rows, Step, Whole

_SQLITE: dict[str, places.Table] = dict.fromkeys(("sqlite_schema", "sqlite_sequence"), SQLITE)
_NAMES = Empty("names, digests and results, and no text", keeps_name=True)


def _all(removal: places.Table, *tables: str) -> dict[str, places.Table]:
    return dict.fromkeys(tables, removal)


def _of(registry: Mapping[str, object]) -> dict[str, places.Table]:
    return {table: entry.removal for table, entry in registry.items()}  # type: ignore[attr-defined]


#: The graph's record of past saves and its other marks stay: a save that waits reads its receipt as the proof of its
#: commit (D3). Only the mark that could prove the emptied file current goes.
_GRAPH_MARK = Rows("key = 'recall_projection_checkpoint'")

#: The three files that a migration from file mode leaves. The removal empties them and keeps them (D3). The tables that
#: triggers write come after the tables that fire them.
_SEARCH_OF_FILE_MODE: dict[str, places.Table] = {
    **_all(places.EVERY_ROW, "fts", "title_fts", "tri", "unit_fts", "name_mention_fts", "wikilink_keys", "semantic_units",
           "unit_row_keys", "unit_categories", "unit_revisions", "pages", "catalogue_changes"),
    "meta": Rows("key LIKE 'recall\\_checkpoint:%' ESCAPE '\\' OR key LIKE 'triple:%'"),
    **_SQLITE,
}
_GRAPH_OF_FILE_MODE: dict[str, places.Table] = {
    **_all(places.EVERY_ROW, "graph_unit_links", "graph_unit_categories", "graph_dependencies", "graph_dependency_coverage", "graph_parent_refs",
           "graph_edges", "graph_nodes", "graph_saved_unit_links", "graph_saved_unit_categories", "graph_saved_dependencies",
           "graph_saved_dependency_coverage", "graph_saved_parent_refs", "graph_saved_edges", "graph_saved_nodes",
           "graph_name_mention_pass_entities", "graph_name_mention_pass"),
    "graph_meta": _GRAPH_MARK,
    "graph_publication_meta": _GRAPH_MARK,
    **_SQLITE,
}
_REFERENCES_OF_FILE_MODE: dict[str, places.Table] = {
    **_all(places.EVERY_ROW, "prior_paths", "identities"), "ref_meta": NO_PAGE, **_SQLITE,
}

_OF_JOB = Rows(
    "job_id IN (SELECT id FROM jobs WHERE binary_rel IN (SELECT value FROM json_each(:free)) "
    "OR sidecar_rel IN (SELECT value FROM json_each(:free)))"
)
_DATASET = (
    "original_path IN (SELECT value FROM json_each(:touched)) OR original_path IN "
    "(SELECT original_path FROM datasets WHERE card_path IN (SELECT value FROM json_each(:touched)))"
)
_DATASET_RECORD = f"SELECT id FROM records WHERE {_DATASET}"
_FROM_CANDIDATE = (
    "subject_path IN (SELECT value FROM json_each(:free)) OR "
    "id IN (SELECT id FROM candidate_paths WHERE path IN (SELECT value FROM json_each(:free)))"
)

#: A whole copy of an index or of the store that nothing reads again.
_LEFT_BEHIND = Files("the index copies that nothing reads", Whole())
_OWNERS = Empty("the owner's own settings, names and decisions", keeps_name=True)

STATE: dict[str, Database | Files] = {
    # -------------------------------------------------------------------------------- the store and its sidecars
    "collections.sqlite": Database("the store", _of(store_guard.REGISTRY), step="store"),
    "collections-derived.sqlite": Database("the summaries of Records", _all(
        Empty("counts over the owner's own Records"), "derived_meta", "derived_collections", "derived_progress",
        "derived_rejections", "derived_touched", "derived_flagged", "rollup_buckets", "rollup_members", "cq_*") | _SQLITE),
    ".embeddings.sqlite": Database("the search by meaning", _of(sidecar_registry.EMBEDDINGS), step="embeddings"),
    ".embeddings.*.sqlite": Database("the search by meaning", _of(sidecar_registry.EMBEDDINGS), step="embeddings"),
    ".embeddings.active": Files("the search by meaning", Empty("the name of the index that serves")),
    ".working-set.sqlite": Database("the index of what a turn is about", _of(sidecar_registry.WORKING_SET)),
    ".context-catalogue.sqlite": Database("the list of pages that a turn can use", _of(sidecar_registry.CONTEXT_CATALOGUE)),
    ".record-words.sqlite": Database("the index of words in Records", _of(sidecar_registry.RECORD_WORDS)),
    ".row-names.sqlite": Database("the index of names in Records", _of(sidecar_registry.ROW_NAMES)),
    ".dataset-values.sqlite": Database("the index of values in tables", {
        "value_fields": Rows(f"rowid IN (SELECT id FROM fields WHERE record_id IN ({_DATASET_RECORD}))"),
        "value_compact": Rows(f"rowid IN ({_DATASET_RECORD})"),
        "fields": Rows(f"record_id IN ({_DATASET_RECORD})"),
        "records": Rows(_DATASET),
        "datasets": places.by_page("original_path", "card_path"),
        "meta": NO_PAGE, **_SQLITE,
    }),
    # ------------------------------------------------------------------------------------- the files of file mode
    ".lexical.sqlite": Database("the search index of file mode", _SEARCH_OF_FILE_MODE, vacuum=True),
    ".graph.sqlite": Database("the graph of file mode", _GRAPH_OF_FILE_MODE, vacuum=True),
    ".refs.sqlite": Database("the page references of file mode", _REFERENCES_OF_FILE_MODE, vacuum=True),
    ".graph-sync*.json": Files("the graph's record of past saves", _NAMES),
    ".graph-commit-receipts/": Files("the graph's record of past saves", _NAMES),
    ".graph-coordination/": Files("the graph's record of past saves", _NAMES),
    # ------------------------------------------------------------------------------------ files that nothing reads
    ".lexical.sqlite.rebuild-*": _LEFT_BEHIND,
    ".lexical.sqlite*.quarantine-*": _LEFT_BEHIND,
    ".lexical-staged-*.sqlite": _LEFT_BEHIND,
    ".graph-rebuild-*": _LEFT_BEHIND,
    ".graph-reset-*/": _LEFT_BEHIND,
    ".freshness.sqlite": _LEFT_BEHIND,
    ".references.sqlite": _LEFT_BEHIND,
    ".deferred_index.sqlite": _LEFT_BEHIND,
    ".deferred-index.json": _LEFT_BEHIND,
    ".media_jobs.sqlite": _LEFT_BEHIND,
    ".media-jobs.json": _LEFT_BEHIND,
    ".idempotency.*": _LEFT_BEHIND,
    ".exomem-vault-store-migration-*/": Files("the copy of a migration that stopped", Whole()),
    # ------------------------------------------------------------------------------------------------ kept copies
    "collections.sqlite.superseded-*": Files("an earlier store that was put aside", Kept(
        "a takeover put the whole store aside", "delete the file in the state folder")),
    "collections.sqlite.exported-*": Files("an earlier store that was put aside", Kept(
        "a return to file mode put the whole store aside", "delete the file in the state folder")),
    "collections-derived.sqlite.exported-*": Files("the summaries of Records", Empty("counts over the owner's own Records")),
    ".foreign-*": Files("a store from another machine that was put aside", Kept(
        "its history differs from this store's", "delete the file in the state folder")),
    "vault-backup/exomem-state-stage/": Files("the staged state of a backup", Kept(
        "a backup copies the state here first", "the next backup replaces it", renewed=True)),
    "vault-backup/sample-*/": Files("a sample that a backup check restored", Kept(
        "a backup check restores one file here", "the next check deletes it", renewed=True)),
    "vault-backup/": Files("the record of backups", Empty("dates and results of backups, and the cache of the backup tool")),
    # ----------------------------------------------------------------------------------- what comes from the pages
    ".claims.sqlite": Database("the claims", {
        "claims": places.by_path("file_path"), **_all(NO_PAGE, "recall_identity", "meta"), **_SQLITE}),
    ".entity-evidence.sqlite": Database("the evidence for Entities", {
        "pages": places.by_path("path"), "meta": NO_PAGE, **_SQLITE}),
    ".artifact-role-state.sqlite": Database("the roles of pages", {
        "rows": places.by_path("key"), "edges": places.by_path("target", "source"), "aliases": places.by_path("path"),
        "meta": NO_PAGE, **_SQLITE}),
    "dreamer.sqlite": Database("the suggestions", {
        "deliveries": _NAMES,
        "candidates": Rows(_FROM_CANDIDATE),
        **_all(places.by_path("path"), "candidate_paths", "seen", "pending", "name_keys", "name_refs", "term_uses"),
        "integrity": _NAMES, "meta": NO_PAGE, **_SQLITE}),
    "sensing/projection.sqlite": Database("the comparisons of pages", {
        **_all(places.by_path("path"), "links", "seeding", "units", "pages"),
        "pairs": places.by_path("path_a", "path_b"),
        "relation_sensed": places.by_path("source_path", "target_path"),
        "sense_jobs": places.naming("request_json"),
        "sense_scopes": NO_PAGE, "meta": NO_PAGE, **_SQLITE}),
    "sensing/readings.sqlite": Database("the record of comparisons", _all(
        Empty("digests and verdicts, and no text", keeps_name=True), "meta", "instruments", "readings") | _SQLITE),
    ".maintenance-jobs.sqlite": Database("the maintenance jobs", {
        "held_evidence": places.by_path("path"), "entries": places.by_path("path"), "jobs": _NAMES, **_SQLITE}),
    ".deferred-index.sqlite": Database("the index work that waits", {
        "write_advisory_result_candidates": Rows(
            "counterpart_rel_path IN (SELECT value FROM json_each(:free)) OR result_id IN (SELECT result_id FROM "
            "write_advisory_results WHERE target_rel_path IN (SELECT value FROM json_each(:free)))"),
        "write_advisory_results": places.by_path("target_rel_path"),
        **_all(_NAMES, "derived_batches", "derived_batch_components", "derived_batch_paths", "pending_recall_rows", "semantic_upserts", "full_upserts",
               "graph_upserts", "graph_failures", "graph_debt_generations", "maintenance_state",
               "vocabulary_provenance_checkpoints", "vocabulary_provenance_sources", "vocabulary_provenance_aliases",
               "vocabulary_provenance_components", "vocabulary_provenance_retired", "vocabulary_provenance_active",
               "vocabulary_notification_reservations", "vocabulary_recovery_jobs", "vocabulary_review_rows",
               "vocabulary_review_families", "vocabulary_review_meta", "vocabulary_review_progress",
               "vocabulary_review_continuations"), **_SQLITE}),
    ".due-state*.json": Files("the list of what is due", Whole(named=True)),
    "..due-state*.tmp": Files("the list of what is due", Whole(named=True)),
    f"{held_fs.PUBLISH_TEMP_PREFIX}*": Files("a write that a stop cut off", Whole(named=True)),
    ".authorization-projections/": Files("the copies that a sharing rule releases", Step("projections")),
    # --------------------------------------------------------------------------- saves, uploads and fetches that wait
    ".write-intake.sqlite": Database("the saves that wait", {
        **_all(Step("saves"), "intake", "intake_titles", "intake_input_preparations", "intake_input_aliases"),
        **_all(NO_PAGE, "intake_declaration_state", "intake_input_totals", "intake_scope_progress",
               "intake_scoped_receipts", "intake_legacy_aliases", "intake_receipt_counts", "intake_admission_totals",
               "intake_kept_totals", "intake_later_counts", "intake_unknown_counts"),
        **_SQLITE}, step="saves"),
    ".write-intake-inputs/": Files("the saves that wait", Step("saves")),
    "kept-files/": Files("the saves that wait", Step("saves")),
    "save-core/": Files("the journals of recent saves", Step("journals")),
    "save-audit/scratch-*/": Files("the copy of the store that a check of saves reads", Whole()),
    "save-audit/": Files("the results of the checks of saves", _NAMES),
    **dict.fromkeys(("held-uploads/", "upload-sessions/", "source-upload-sessions/", "upload-handoffs/",
                     "source-upload-handoffs/", "upload-status/"), Files("the uploads that wait", Step("uploads"))),
    **dict.fromkeys(("link-acquisition/", "link-acquisition-staging/", "link-comments/"),
                    Files("the fetches of its link", Step("links"))),
    **dict.fromkeys(("cloud-imports/", "local-imports/", "cloud-import-walks/", "import-expansion/", "import-filing/"),
                    Files("the record of imports", _NAMES)),
    # ------------------------------------------------------------------------------------- pictures, recordings, files
    ".clip.sqlite": Database("the search of pictures", {
        "images": places.by_path("file_path"), "images_new": places.by_path("file_path"),
        **_all(NO_PAGE, "space", "meta"), **_SQLITE}),
    "faces/index.sqlite": Database("the faces in pictures", {
        **_all(places.by_path("page"), "faces", "scanned_pages", "exclusions"),
        **_all(NO_PAGE, "groups", "face_setting", "meta"), **_SQLITE}, step="media"),
    "faces/people.sqlite": Database("the people whom the owner named", {
        "exclusions": places.by_path("page"),
        **_all(_OWNERS, "people", "group_people", "threshold_overrides", "face_setting", "groups", "meta"),
        **_SQLITE}, step="media"),
    "faces/": Files("the faces in pictures", Empty("locks and settings")),
    "voice-prints/prints.sqlite": Database("the voices in recordings", {
        "prints": places.referring("source_ref"),
        # What a recording gave before its result was filed names no page. Losing it costs that recording its prints.
        "waiting": places.EVERY_ROW,
        "voices": Empty("a number, a date and a state"), "consent": NO_PAGE, **_SQLITE}),
    "voice-prints/": Files("the voices in recordings", Empty("locks and settings")),
    "face-deletion/": Files("the record of deleted faces", Empty("dates and counts")),
    ".media-previews/": Files("the previews", Step("media")),
    "media-progress/": Files("the transcription in progress", Step("media")),
    "held-exports/": Files("the exports of held edits", Step("exports")),
    ".media-jobs.sqlite": Database("the work on recordings and pictures", {
        "media_job_results": _OF_JOB, "speech_progress": _OF_JOB,
        "jobs": places.by_path("binary_rel", "sidecar_rel"),
        **_all(Step("replicas"), "media_replicas", "media_replica_queue", "media_damaged_versions"),
        **_all(_NAMES, "media_bindings", "media_bindings_staged", "media_reference_rows", "media_reference_rows_staged",
               "media_policy_filings", "media_policy_filings_staged", "media_version_*", "media_protections",
               "media_releases", "media_cache", "media_cache_*",
               "media_access", "media_demands", "media_owner_census", "media_drain", "media_offload_refusals",
               "media_policy_budget", "media_policy_transfers", "media_policy_sweep", "media_policy_demand",
               "media_damaged_digests", "media_replica_counts", "media_replica_buckets", "media_replica_census",
               "media_replica_generation", "media_replica_demands", "media_replica_reach", "media_replica_samples",
               "media_store_ids", "media_key_exports", "media_replica_decrypt_proofs"),
        "runtime": NO_PAGE, "meta": NO_PAGE, **_SQLITE}, step="media"),
    "original-fixity/*.kept": Files("the copies that an integrity check kept", Step("originals")),
    "original-fixity/fixity.sqlite": Database("the integrity checks of originals", {
        "originals": places.by_path("path"), "meta": NO_PAGE, **_SQLITE}),
    ".voice_profiles.json": Files("the voices that the owner enrolled", Empty(
        "an average of each voice under the name that the owner gave")),
    "media-store.json": Files("the settings of media stores", NO_PAGE),
    ".media-worker.lock": Files("locks", NO_PAGE),
    "procedure-approval.key": Files("the key of the owner's approvals", NO_PAGE),
    ".media-drain-record": Files("locks", NO_PAGE),
    # ------------------------------------------------------------------------------------- names, dates and results
    ".governance.sqlite": Database("the sharing rules and their record", _all(_NAMES,
        "compiled_policy", "receipt_instance", "receipts_head", "receipt_secrets", "withhold_tokens",
        "governance_proposals", "governance_operation_journals", "governance_operation_components",
        "governance_session_grants", "governance_session_purpose", "governance_session_purpose_staging",
        "governance_policy_archives", "governance_legacy_authority", "governance_authorization_sessions",
        "compiled_policy_generations", "catalog_generation_descriptors", "governance_projection_namespaces",
        "active_governance_tuple", "governance_activation_store", "governance_tuple_publications",
        "governance_schema_migrations") | {"meta": NO_PAGE} | _SQLITE),
    ".generated-fragments.sqlite": Database("the record of generated files", _all(
        _NAMES, "checkpoint", "images", "members", "copies", "uncertainties") | _SQLITE),
    ".served-context.sqlite": Database("the record of what a turn was given", _all(
        _NAMES, "served_context", "catalogue_offers", "skill_invocations") | _SQLITE),
    ".brief-watermarks.sqlite": Database("what each reader last saw of a brief", _all(_NAMES, "brief_watermarks") | _SQLITE),
    ".working-set-heat.sqlite": Database("which pages were used", _all(
        _NAMES, "heat_events", "attributed", "heat_sessions", "heat_meta", "meta", "learning_misses") | _SQLITE),
    # A read that the door compared is kept with its request, as in the call log, and with no part of its reply.
    ".read-door-shadow.sqlite": Database("the record of compared reads", _all(
        _NAMES, "reads", "tallies", "judged_tallies", "withdrawn") | _SQLITE),
    "*.vocabulary-authority.sqlite": Database("the permissions of vocabulary changes", _all(_NAMES,
        "metadata", "activation", "authorities", "reservations", "reservation_authorities", "authority_uses",
        "authority_requests", "owner_decisions") | _SQLITE),
    "*.vocabulary-authority.activation.json": Files("the permissions of vocabulary changes", NO_PAGE),
    "writer-leases.sqlite": Database("locks", _all(NO_PAGE, "leases", "lease_schema_fences",
        "lease_collection_store_fences", "lease_collection_store_fence_history", "shared_state") | _SQLITE),
    "hosted-security.sqlite": Files("sign-in sessions", NO_PAGE),
    "upload-commit-credit.sqlite": Database("the space that uploads may use", _all(
        NO_PAGE, "credits", "credit_total", "store_pages") | _SQLITE),
    "source-import-intents/": Files("the imports that were interrupted", _NAMES),
    "import-renames/": Files("the record of renamed files", _NAMES),
    "outside-renames/": Files("the record of renamed files", _NAMES),
    "pointer-writes/": Files("the record of changed links", _NAMES),
    "pointer-write-operations/": Files("the record of changed links", _NAMES),
    "relocate-preparations/": Files("the record of planned moves", _NAMES),
    "identity-rewrite.jsonl": Files("the record of changed links", _NAMES),
    "markdown-original-repair.jsonl": Files("the record of repaired originals", _NAMES),
    ".review-state.json": Files("the owner's decisions on suggestions", _OWNERS),
    "..review-state.json.*.tmp": Files("the owner's decisions on suggestions", _OWNERS),
    ".access-rules.json": Files("the owner's sharing rules", _OWNERS),
    "..access-rules.json.*.tmp": Files("the owner's sharing rules", _OWNERS),
    "connected-sources/": Files("the state of connected sources", _NAMES),
    "relation-census/": Files("the count of links by kind", _NAMES),
    "client-skill-copies/": Files("the skills that each app has", NO_PAGE),
    "client-tool-lists/": Files("the tools that each app has", NO_PAGE),
    # Copies of public pages that end by themselves after hours or days. A later question reads the page again.
    "video-captions/": Files("the captions of public videos", Whole()),
    "public-page-replies/": Files("the public pages read in the last hours", Whole()),
    "public-page-spending/": Files("what the reads of public pages have cost", NO_PAGE),
    ".media-restore-throughput": Files("how fast originals came back", NO_PAGE),
    "audit-counts.json": Files("the counts of the daily check", NO_PAGE),
    ".media-storage-record": Files("the space that media files use", NO_PAGE),
    ".app-update-notices.json": Files("notices of new releases", NO_PAGE),
    "..app-update-notices.json.*.tmp": Files("notices of new releases", NO_PAGE),
    "records-asked.json": Files("the questions already asked", _NAMES),
    ".ownership-*": Files("the questions already asked", _NAMES),
    "..ownership-*.tmp": Files("the questions already asked", _NAMES),
    "name-drift-refusals.json": Files("the questions already asked", _NAMES),
    ".source-retirement-generation": Files("the change history", NO_PAGE),
    ".state-migration.*": Files("the record of moved state files", _NAMES),
    "metrics-snapshot.json": Files("counters", NO_PAGE),
    # -------------------------------------------------------------------------------------------- the owner's Records
    ".collection-archive/": Files("the earlier files of Records", Empty("the owner's own Records", keeps_name=True)),
    ".exomem-collection-*": Files("the earlier files of Records", Empty("the owner's own Records", keeps_name=True)),
    "collections-preflight-*/": Files("the earlier files of Records", Empty("the owner's own Records", keeps_name=True)),
    "collection-import-finish.json": Files("the earlier files of Records", NO_PAGE),
    # The folders that hold a lock alone. The files of a running step that lie beside it have no name there.
    **dict.fromkeys(("archive-members/", "import-uploads/", "media-binding-rebuild/", "reconcile/", "image-view/"),
                    Files("locks", NO_PAGE)),
    "*.lock": Files("locks", NO_PAGE),
    # Last, so that each copy that the code makes keeps its own entry. No code makes one that only this entry names.
    "collections.sqlite.*": Files("a copy of the store that was put aside", Kept(
        "the whole store was copied to the state folder by hand", "delete the file in the state folder")),
}

#: The folder that the service keeps for all its vaults.
SERVICE: dict[str, Database | Files] = {
    "idempotency-*.sqlite": Database("the answers kept for a repeated request", {
        "mutations": Step("receipts"),
        **_all(_NAMES, "terminal_withheld", "capture_attempt_ledger", "capture_attempts", "capture_attempt_custody",
               "capture_attempt_residue", "source_result_publications", "source_native_bindings",
               "source_erasure_operations", "source_erasure_progress"),
        **_SQLITE}, step="receipts"),
    "idempotency-owners/": Files("locks", NO_PAGE),
    "mutation-locks/": Files("locks", NO_PAGE),
    "*.lock": Files("locks", NO_PAGE),
    "commit-generations/": Files("the change history", NO_PAGE),
    "reserved-identity-generations/": Files("the change history", _NAMES),
    "writer-grant-*.db": Files("locks", NO_PAGE),
}

#: The log folder of the service, which is not below a vault's state folder.
LOGS: dict[str, Files] = {
    "*": Files("the logs", Empty("times, names, results and the owner's own questions", keeps_name=True)),
}

#: What a stopped save or media job leaves in the system's temporary folder. No name there says whose it is.
TEMPORARY: dict[str, Files] = dict.fromkeys(
    ("exomem-track-*", "exomem-ocr-*", "exomem-scene-frame-*", "kb_diar_*", "transcript-match-*", "exomem-artifact-*",
     "exomem-correction-*"),
    Files("temporary files of a stopped save or media job", Kept(
        "their names do not say which vault or file they belong to",
        "delete them in the system's temporary folder while no job runs")),
)

#: A SQLite file's companions follow the file itself.
COMPANIONS = ("-wal", "-shm", "-journal")


def database_name(name: str) -> str:
    """The SQLite file that a companion belongs to, or the name itself."""
    for suffix in COMPANIONS:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def key_of(relative: str, *, folder: bool = False, registry: Mapping[str, object] = STATE) -> str | None:
    """The registry key that names this file, or this whole folder."""
    name = relative + "/" if folder else database_name(relative)
    return next((key for key in registry if fnmatchcase(name, key)), None)


def walk(directory: Path) -> Iterator[tuple[str, Path]]:
    """Each place below the state folder: a file, or a folder that one entry covers. Links are not followed."""
    pending = [directory]
    while pending:
        current = pending.pop()
        try:
            entries = sorted(current.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            continue
        for entry in entries:
            relative = entry.relative_to(directory).as_posix()
            if entry.is_symlink() or not entry.is_dir():
                yield relative, entry
            # A folder whose own entry covers it stops here, unless an earlier entry names something inside it.
            elif (key := key_of(relative, folder=True)) is None or _inside(relative, key):
                pending.append(entry)
            else:
                yield relative + "/", entry


def _inside(folder: str, covering: str) -> bool:
    """Whether an entry before ``covering`` names a file or a folder inside ``folder``."""
    for key in STATE:
        if key == covering:
            return False
        if key.startswith(folder + "/"):
            return True
    return False


def unnamed(directory: Path) -> list[str]:
    """The files below the state folder that no entry names."""
    found = []
    for relative, path in walk(directory):
        if entry_of(relative) is None:
            found.append(path.relative_to(directory).as_posix())
    return found


def entry_of(relative: str) -> str | None:
    """The key that names a place of ``walk``, or the key of a folder above it."""
    if (own := key_of(relative.rstrip("/"), folder=relative.endswith("/"))) is not None:
        return own
    parts = relative.rstrip("/").split("/")[:-1]
    for end in range(len(parts), 0, -1):
        if (key := key_of("/".join(parts[:end]), folder=True)) is not None:
            return key
    return None
