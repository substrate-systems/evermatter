# adoption-studio Specification

## Purpose
Provide a durable, resumable, governed workflow for bringing an existing folder of material into the knowledge base: read-only scan, server-materialized selection, exact preview bound to plan identity, apply with write-time re-validation, and reviewable agent proposals. Originals are never modified, and interrupted, partial or stale runs are visible and recoverable.

## Requirements

### Requirement: Deterministic read-only scan and candidate inventory

`adoption_studio(action="start")` SHALL perform a read-only `overview` scan of the target subtree and record, in the run object, a compact `scan_summary`, `pack_suggestions`, and a candidate `inventory` containing every adoption-relevant file outside `Knowledge Base/` with its vault-relative path, byte size, mtime, and import form (`text` for a text-like suffix, `artifact` for any other regular file). `start` SHALL accept an optional `collection` label and SHALL default it to the scanned folder's name, or to the single top-level folder inside an `_Imports/<import_id>/` stage. A skipped hidden folder SHALL be recorded as one inventory row with its file count and reason. Ineligible candidates SHALL be retained in the inventory with a machine-readable `reason` (never silently dropped), the inventory SHALL be capped at a configurable `max_candidates` with an explicit `inventory_truncated` counter, and a stat-based `inventory_fingerprint` SHALL be computed over the sorted eligible rows. The scan SHALL write nothing outside the run object. `start` SHALL require `Knowledge Base/` to exist and refuse with `KB_NOT_INITIALIZED` unless `initialize_kb=true`, in which case it initializes the scaffold first; pure pre-init discovery remains `adopt_vault(mode="scan-only")`, unchanged.

#### Scenario: Scan snapshots an eligible-only inventory deterministically

- **WHEN** `start` runs twice against an unchanged subtree
- **THEN** both runs record the same eligible candidate rows in the same order and the same `inventory_fingerprint`
- **AND** ineligible files (for example already-governed paths or files over the artifact ceiling) appear in the inventory with a `reason` rather than being omitted
- **AND** no file outside the run object is created or modified

#### Scenario: Non-text files are eligible as artifacts

- **WHEN** `start` scans a folder holding Markdown notes, a PDF, a PNG image, an audio file and a video file
- **THEN** every one of them is an eligible inventory row
- **AND** the notes have import form `text` and the other files have import form `artifact`

#### Scenario: Start refuses an uninitialized vault unless asked to bootstrap

- **WHEN** `start` is called and `Knowledge Base/` does not exist
- **THEN** it is refused with `KB_NOT_INITIALIZED` and writes nothing
- **AND** calling `start` with `initialize_kb=true` first initializes the scaffold and then records the run

### Requirement: Durable resumable run object

An adoption run SHALL be a canonical-file-backed object stored under `Knowledge Base/_Adoption/runs/<run_id>/` as `run.json` (lifecycle, selection, plan, outcomes) and `proposals.json` (agent proposals), each written only through `vault.batch_atomic_write` so it inherits the access-tier backstop and writer-lease fence. The run SHALL be fully reconstructable after a process restart with no dependence on any rebuildable sidecar or in-memory state. `status` without a `run_id` SHALL list runs newest-first; The internal browser `status` with a `run_id` SHALL return the full run document plus computed `staleness`, an `interrupted` flag, a `proposals_summary`, and product-shaped `next_actions`.

#### Scenario: A run survives a process restart

- **WHEN** a run is created, a selection is set, and the process restarts
- **THEN** `status(run_id=...)` returns the run in its persisted phase with its selection intact, reconstructed from the on-disk `run.json`

#### Scenario: Listing runs is read-only and newest-first

- **WHEN** `status` is called with no `run_id`
- **THEN** it returns compact rows (id, phase, created, counts) ordered newest-first
- **AND** no run object or vault file is modified

### Requirement: Server-materialized selection rules with per-path validation

`adoption_studio(action="select")` SHALL accept a folder-rule selection payload `{include, exclude, overrides, include_junk}` and materialize the concrete file set **server-side** so the client never enumerates thousands of files. An `include` folder rule MAY carry a `source_kind` and a `domain`; `select` SHALL resolve each through the vault's Source taxonomy registry, SHALL accept only a registered result, and SHALL refuse a rule whose key is unregistered or a near miss, with the resolver's close match, without changing the selection. Rule classification SHALL be part of the selection identity. Each materialized path SHALL record the classification of the deepest rule that selects it. Each materialized path SHALL be validated against the inventory and rejected per-path with a machine-readable code — `NOT_IN_INVENTORY`, `TOO_LARGE`, or `ALREADY_GOVERNED` — never silently dropped. Any selection change SHALL clear any existing plan and return the run to phase `selecting`. Inventory drill-in SHALL be available with offset paging so the UI can page bounded file lists.

#### Scenario: Folder rules materialize a validated file set

- **WHEN** `select` is called with `include` of a folder, an `exclude` of a subfolder, an `overrides` list, and `include_junk=false`
- **THEN** the server materializes the concrete selected paths from the depth-capped tree and records them
- **AND** any oversized, missing, or already-governed path is returned in a per-path rejection list with its code

#### Scenario: A deeper rule overrides its ancestor

- **WHEN** `select` is called with `exclude` of a folder and `include` of one of its subfolders (the UI's uncheck-parent, re-check-child gesture)
- **THEN** rules apply in ascending path depth so the subfolder's files stay selected while the rest of the excluded folder is dropped
- **AND** a file-path `exclude` is the deepest rule of all and wins over its folder's rule

#### Scenario: A folder rule classifies its files from the registry

- **WHEN** `select` includes one folder with a registered `source_kind` and `domain`, and another folder with no classification
- **THEN** the first folder's paths record that kind and domain, and the second folder's paths record no classification
- **AND** a rule naming an unregistered kind is refused with a close match, and the stored selection is unchanged

#### Scenario: Changing the selection invalidates the plan

- **WHEN** a run in phase `planned` receives a `select` call that changes the materialized set or a rule's classification
- **THEN** the stored plan is cleared and the phase returns to `selecting`

### Requirement: Exact-action preview bound by plan identity

`adoption_studio(action="plan")` SHALL read and sha256-hash each selected file at plan time, compute the exact deterministic target path, title, and frontmatter for each item, record any skipped items with a code, and persist a `plan` carrying a `plan_id` derived from the selection hash and the complete planned actions: each item's destination, classification, provenance fields, rendered link projection, and original hash. Destinations SHALL be allocated before links resolve and SHALL NOT change afterwards. A text item that is not valid UTF-8 SHALL plan as an artifact. A classified item's target SHALL be in its kind's Source directory (`Sources/<Kind>/<Domain>/`); an unclassified item's target SHALL be in `Sources/Imported/`. For a text item, `plan` SHALL read its wikilinks, embeds, and local Markdown links and images with the shared parsers, and SHALL resolve each target against the planned items and earlier imports by exact collection-relative path, then note-relative path, then unique basename, then unique front-matter alias, leaving an ambiguous or missing target unresolved, and SHALL record the resolved targets, the unresolved targets, the aliases it carries, its tags, and any tag the vault's tag normalization rejects. A text item's tags SHALL be its front-matter tags followed by the inline `#tags` of its body that the shared Markdown parser reads outside code, comments and escapes; a hash inside code SHALL NOT become a tag. `plan` SHALL check each item against earlier imports by `import_collection` and `collection_path` (falling back to `imported_from` for an import that lacks them, and reading each `also_imported_from` entry of a Source as an earlier import of its own), SHALL record `existing_ref` for an item whose original an earlier import holds with the same bytes, and SHALL record the latest earlier Source as `previous_import` for an item whose bytes changed. `plan` SHALL also check each item's bytes against the vault's stored originals and Source payloads of the same lane through the duplicate-handling index, and against every earlier item of the same plan. An item whose bytes the vault stores under another path or collection SHALL record `existing_ref` and the import mapping that `apply` would add. An item whose bytes an earlier item of the plan holds SHALL record `duplicate_of` naming that item, SHALL plan no Source or artifact of its own, and SHALL resolve links to it as links to that earlier item. The plan SHALL report the total bytes that `apply` will write, which exclude every such item. A warning the plan raises, such as an earlier import of the collection from another root, SHALL appear in the plan's `warnings` and in the top-level `warnings` of every reply for that run, where the mutation terminal reads the warning texts and the warning count. When the remaining request budget falls below its margin, `plan` SHALL stop, return `progress` and a `continuation`, and continue on a call that passes that cursor. `plan` SHALL write nothing outside the run object (targets are previewed, not created). The preview a caller sees SHALL be exactly what a subsequent `apply` commits, or `apply` SHALL refuse.

#### Scenario: Plan previews exact targets without writing

- **WHEN** `plan` runs over a non-empty selection
- **THEN** each item records its `original_sha256`, exact `target_path`, `title`, and `frontmatter`, and a stable `plan_id` for identical inputs
- **AND** a byte snapshot of the vault before and after `plan` is identical outside the run object

#### Scenario: Replacement cannot redirect an original read

- **WHEN** a selected original or its parent is replaced with a link during planning or apply
- **THEN** retained no-follow custody prevents the read from following that link
- **AND** a changed binding produces a coded refusal before publication instead of importing bytes from the replacement

#### Scenario: Plan resolves links without guessing

- **WHEN** a planned note links to another planned note by path, embeds a planned image by basename, links to a third note through its front-matter alias, and links to a basename that two planned notes share
- **THEN** the first three targets are recorded as resolved to those items' frozen target paths
- **AND** the shared basename is recorded as unresolved

#### Scenario: Plan reads inline tags outside code

- **WHEN** a planned note carries a front-matter tag, an inline `#tag` in its body, and a hash inside an inline code span and inside a fenced code block
- **THEN** the item's tags are the front-matter tag followed by the inline tag
- **AND** neither hash inside code is a tag

#### Scenario: Plan recognizes an earlier import

- **WHEN** a collection that an earlier run imported is staged again under a new location with the same `collection` label and one note changed
- **THEN** every unchanged item records the `existing_ref` of its earlier Source
- **AND** the changed note plans as a new item that names its earlier Source as `previous_import`

#### Scenario: Apply refuses a stale plan

- **WHEN** `apply` is called with a `plan_id` that does not equal the stored plan's id, or the current selection hash no longer matches the plan's selection hash
- **THEN** it is refused with `PLAN_STALE` and writes nothing

#### Scenario: A tree holds two identical photos

- **WHEN** `plan` runs over a tree whose two photos have identical bytes in different folders
- **THEN** the first photo plans as a new Source with its artifact
- **AND** the second records `duplicate_of` naming the first and plans no Source or artifact
- **AND** the reported bytes to write count the photo once

#### Scenario: A tree repeats bytes the vault already stores

- **WHEN** `plan` runs over a file whose bytes a Source from another import already stores under a different collection path
- **THEN** the item records that Source's `existing_ref` and the mapping `apply` would add
- **AND** the plan writes nothing outside the run object

### Requirement: Governed apply with write-time re-validation

`adoption_studio(action="apply")` SHALL process the planned items that have no outcome yet, in plan order, in chunks bounded by item count and bytes. For each item it SHALL re-read the original bytes and re-verify the sha256 against the value captured at `plan` immediately before writing. Before each write it SHALL repeat the collection identity check and the duplicate lookup under its mutation guard. Each chunk SHALL commit its text pages, streamed artifacts, outcomes, Sources index, top index and log update in one `batch_atomic_write`, and, outside crash recovery, an item planned as `duplicate_of` that falls back to storing its own copy SHALL commit in a `batch_atomic_write` after the chunk's other items. Index and log updates SHALL use the actual destinations. Artifact writes SHALL use the Source artifact seam shared with capture and SHALL keep the original bytes. An extraction request SHALL follow each artifact commit. An item whose bytes changed SHALL be excluded with per-item outcome `SOURCE_CHANGED`; a missing item SHALL be excluded with `NOT_FOUND`; an item whose frozen destination another writer now occupies SHALL fail with `TARGET_OCCUPIED` and SHALL NOT move; an item with `existing_ref`, or one that the identity check finds already committed, SHALL record `already-applied` with that ref and write no Source and no artifact. Where such an item's own `import_collection` and `collection_path` are not yet recorded on that Source, `apply` SHALL add one import mapping to that Source's frontmatter under the mutation guard, guarded by the page's content hash and leaving its captured text and original bytes unchanged, and SHALL mark the outcome `mapped: true`. Where they are recorded, it SHALL write nothing. An item planned as `duplicate_of` another item SHALL do the same against that item's Source once that item has committed, and SHALL record `already-applied` with that Source's ref. For an item planned with an import mapping or as a `duplicate_of`, `apply` SHALL confirm the Source that the plan named, its `existing_ref` or the Source of the item it repeats, by reading that Source's stored bytes again, without the duplicate index. When that Source is missing, no longer holds the bytes or cannot be written by the caller, and the duplicate lookup finds no other Source that holds them and that the caller can write, `apply` SHALL store the item's own bytes as an ordinary item and mark its outcome `stored_own_copy`, and SHALL NOT fail it as `PLAN_STALE`. A re-run item of an unchanged path, which the plan found by its earlier import and planned with no mapping, SHALL still fail `PLAN_STALE` when its earlier Source page or artifact is missing or the page records a different hash for that path, so that a re-plan sees the current vault. Applied Sources SHALL carry `imported_from`, `import_collection`, `collection_path`, and `original_sha256` provenance for the first path that stored them, and one `also_imported_from` entry (`imported_from`, `import_collection`, `collection_path`) for each further path, so that every source path is recorded. A text Source SHALL carry the original text verbatim in its fenced capture, so that the captured text encodes to bytes whose sha256 equals `original_sha256`, and its resolved links in a generated `## Links` section outside that fence. When the remaining request budget falls below its margin, `apply` SHALL stop between commits and return `progress` (`applied`, `remaining`, `total`) and a `continuation`; an `apply` passing that cursor with the same `plan_id` SHALL continue, and an `apply` repeating an earlier cursor SHALL return that call's result again. The phase SHALL become `applied` only when every planned item has an outcome. The result SHALL include `verified_unchanged` and `verified_total` counts from a post-apply re-hash of the originals handled by that call. The result SHALL include `skipped_duplicates`: the count of the run's items that it did not store because a Source already held their bytes, whether an earlier item of the plan or an earlier run stored them. The default reply of `apply` SHALL carry it as `skipped_duplicates`, and `response_detail="full"` SHALL also hold it under `diagnostics.apply_result`. A `plan`/`apply` invalidated by inventory drift SHALL surface `ADOPTION_SOURCE_CHANGED` so the client can re-scan while preserving the still-valid selection.

#### Scenario: Apply copies with provenance and leaves originals byte-identical

- **WHEN** `apply` commits a validated plan
- **THEN** each imported Source carries `imported_from`, `import_collection`, `collection_path`, and `original_sha256`, the Sources index and log are updated with each call, and every original file is byte-identical before and after
- **AND** the result reports `verified_unchanged` equal to `verified_total`

#### Scenario: Attachments and links land together

- **WHEN** `apply` commits a plan holding a note that embeds a planned PDF and links to another planned note
- **THEN** the PDF is a Source whose artifact bytes equal the original
- **AND** the note's Source holds the original text verbatim in its fenced capture and a `## Links` section with links to the PDF's Source and the other note's Source
- **AND** an extraction request exists for the PDF

#### Scenario: A large plan finishes over several calls

- **WHEN** `apply` reaches its request budget with items remaining
- **THEN** it returns `progress` with a nonzero `remaining` and a `continuation`
- **AND** calls that pass each returned cursor commit only the remaining items, each item once, until `remaining` is zero and the phase is `applied`
- **AND** repeating an earlier cursor returns that call's result again and writes nothing

#### Scenario: A source changed after plan is excluded, not fatal

- **WHEN** one selected original is modified between `plan` and `apply` and others are unchanged
- **THEN** the changed item records outcome `SOURCE_CHANGED`, the unchanged items are applied, and the run phase becomes `partial`

#### Scenario: Identical photos import as one original with both paths

- **WHEN** `apply` commits a plan whose two photos have identical bytes
- **THEN** one Source and one artifact exist, byte-identical to the photo
- **AND** the Source records the second photo's path in `also_imported_from`
- **AND** the second item's outcome is `already-applied` with `mapped: true` and the first item's ref
- **AND** the `apply` reply reports `skipped_duplicates` of 1

#### Scenario: Apply needs no duplicate index for a Source the plan named

- **WHEN** `apply` commits a plan with two identical photos while the duplicate index is not built
- **THEN** the second item's outcome is `already-applied` with `mapped: true` and the first item's ref, and the run reaches `applied`
- **AND** when the first photo changed after the plan, the second item is stored as a Source of its own with `stored_own_copy` in its outcome, not failed as `PLAN_STALE`

#### Scenario: A plan warning reaches the reply's warning count

- **WHEN** a collection that an earlier run imported from one root is planned from another root
- **THEN** the plan reply and the apply reply each carry that warning in `warnings`
- **AND** `diagnostics.operational.warnings_count` counts it under `response_detail="full"`

#### Scenario: A second run writes nothing

- **WHEN** the same tree is planned and applied again unchanged
- **THEN** every item reports `already-applied` and no file in the vault changes

#### Scenario: The staging root moves

- **WHEN** the same collection is staged under a new root and imported again with the same collection label
- **THEN** every item matches by collection path and the run writes nothing

#### Scenario: A file is renamed inside the collection

- **WHEN** one file of an imported collection is renamed and the collection is imported again
- **THEN** the renamed item reports `already-applied` and adds one import mapping for its new collection path
- **AND** the next run writes nothing

### Requirement: Per-item outcomes, partial results, and failed-subset retry

The run SHALL record a per-path outcome (`applied`, `failed`, `skipped`, or `already-applied`) with a code for failures and, for `already-applied`, the ref of the Source that holds the original. When some items apply and others fail the phase SHALL be `partial`; when none apply it SHALL be `failed`. `apply(retry_failed=true, only_paths=[...])` SHALL re-plan and re-apply only the failed subset in place with fresh hashes, and re-applying an already-applied item SHALL be an idempotent `already-applied` skip. A failed text batch SHALL roll back only the items of that call, and a commit whose state is unknown SHALL be resolved by the identity check on the next call. The UI-facing retry SHALL be expressible as `scope:"failed"`.

#### Scenario: Retry re-applies only the failed subset

- **WHEN** a run is `partial` and the previously failed original is restored, then `apply` is called with `retry_failed=true`
- **THEN** only the failed subset is re-planned and applied, previously applied items are left untouched, and the phase becomes `applied`

#### Scenario: Re-applying an applied item is idempotent

- **WHEN** `apply` is re-run over a plan whose items already have `applied` outcomes
- **THEN** those items report `already-applied` and no duplicate Source is created

#### Scenario: A second run over the same collection writes nothing

- **WHEN** a new run selects, plans and applies a collection that an earlier run imported, unchanged
- **THEN** every item reports `already-applied` with its earlier Source's ref
- **AND** no Source page or artifact is created

### Requirement: Interrupted apply is visible and recoverable

An interrupted apply SHALL retain its plan, original mutation identity and resolved invocation scope. Status SHALL distinguish interrupted work from a budget stop and retain any continuation. An exact retry SHALL reconcile committed items and complete only the original invocation's pending work. Partial custody SHALL NOT establish that the whole call completed. Unprovable legacy scope SHALL remain explicitly unresolved.

#### Scenario: A crashed apply is reported and can resume

- **WHEN** the run is left in phase `applying` with incomplete outcomes
- **THEN** status reports `interrupted: true`
- **AND** an exact apply retry reconciles the original invocation without duplicating applied items

#### Scenario: A committed chunk has no mutation terminal

- **WHEN** an apply commits a chunk, stops before its terminal persists, and receives an identical retry
- **THEN** the service reconciles that invocation under the original mutation identity and completes its pending validated work
- **AND** it creates no duplicate Source, artifact or draft note and preserves original hashes

#### Scenario: A failed-only request stops before note settlement

- **WHEN** a failed-only invocation saves its Source and stops before saving its owed note
- **THEN** its exact retry retains the original failed subset and completes that note once
- **AND** changed outcome status does not remove the item from the invocation

#### Scenario: Abrupt interruption exposes part of a chunk

- **WHEN** interruption exposes a planned Source before its artifact or canonical bookkeeping exists
- **THEN** recovery validates the owned post-image, completes only missing matching components and records truthful outcomes
- **AND** a conflicting target is preserved and reported rather than overwritten

#### Scenario: An old subset has no sufficient scope evidence

- **WHEN** a legacy unknown invocation cannot prove its original subset
- **THEN** recovery reports that specific unresolved boundary and preserves the run, Sources and staging
- **AND** it does not widen the invocation or recommend a new mutation identity

#### Scenario: A budget stop is remaining work, not a crash

- **WHEN** apply returns a budget stop with pending items
- **THEN** status reports remaining work and the bound continuation without calling it interrupted

### Requirement: Cancellation rules preserve applied work

`adoption_studio(action="cancel")` SHALL be allowed from `selecting`, `planned`, `partial`, `failed`, and a budget-stopped `applying` run with an open continuation. It SHALL record `{at, why}` and set phase `cancelled`. It SHALL refuse `applying` without an open continuation with `CANCEL_DURING_APPLY`. It SHALL refuse `applied` and `done` with `ALREADY_APPLIED`. Cancellation SHALL preserve copied Sources and originals.

#### Scenario: Cancel closes a pre-apply run

- **WHEN** `cancel` is called on a run in `selecting` or `planned`
- **THEN** the phase becomes `cancelled` with the recorded reason and no vault Source is created or removed

#### Scenario: Cancel is refused mid-apply and post-apply

- **WHEN** `cancel` is called while the phase is `applying` without an open continuation
- **THEN** it is refused with `CANCEL_DURING_APPLY`
- **AND** calling `cancel` after the phase is `applied` is refused with `ALREADY_APPLIED` and applied Sources survive

#### Scenario: Cancel closes a budget-stopped run

- **WHEN** `cancel` is called after an apply budget stop with an open continuation
- **THEN** the phase becomes `cancelled` with the recorded reason
- **AND** copied Sources and every original remain unchanged

### Requirement: Three-layer staleness detection

The run SHALL detect drift at three layers: a stat-level `inventory_fingerprint` for cheap `status` staleness flags (`stale_paths`), a per-source sha256 captured at `plan` and re-verified per item at `apply` (`SOURCE_CHANGED`), and per-proposal content-hash `bindings` re-verified at `apply-proposal` alongside each governed op's own compare-and-swap. Identity-only refs SHALL NOT be used as staleness guards.

#### Scenario: Status flags a stale selection

- **WHEN** a selected original is touched after `plan`
- **THEN** `status` reports that path in `stale_paths`
- **AND** the underlying originals remain unmodified

### Requirement: Bounded read-only AdoptionWorkItem

`adoption_studio(action="work-item")` SHALL return a deterministic bounded context pack — measurements plus recorded content only, with zero judgment — carrying the run ref and fingerprint, an explicit `constraints` statement that the agent cannot write to the vault and may only submit structured proposals, per-source recorded titles/hashes and capped excerpts with explicit truncation, existing-KB adjacency via the same deterministic retrieval `compile_proposal` uses, and a per-kind proposal schema summary. It SHALL be read-only and honor explicit caps (`max_sources`, `max_chars_per_source`) reported in a `limits` block.

#### Scenario: The work item is bounded, honest, and read-only

- **WHEN** `work-item` is requested with more applied sources than `max_sources`
- **THEN** it returns at most `max_sources` sources with `limits` reporting `shown`, `total`, and `truncated`, and each over-length excerpt marked `excerpt_truncated`
- **AND** the `constraints` text is present and no vault file is written

### Requirement: Structured proposal lifecycle for five kinds

`adoption_studio(action="propose")` SHALL accept proposals of kind `compilation`, `entity`, `relation`, `supersession`, or `reconciliation`, each carrying a required `why`, a kind-specific `payload`, and `bindings` (`run_fingerprint` plus per-source content hashes). Submission SHALL write only `proposals.json`. Validation SHALL be two-phase: at `propose`, full structural, schema, and registry validation — invalid proposals persist with `status:"invalid"` and findings (auditable, never appliable) while valid ones persist as `proposed` with a ref and fingerprint; at `apply-proposal`, everything is re-validated live. A proposal SHALL be applied ONLY through the existing governed leaves (`remember` for compilation, `link` for entity, governed `edit` for relation, `replace_memory` for supersession, and the resolved sub-kind for reconciliation) — `adoption_proposals` SHALL never write Markdown directly.

#### Scenario: Propose validates each kind and never touches Markdown

- **WHEN** a batch containing an unknown `relation_type`, a bad `note_type`, and a valid compilation is proposed
- **THEN** the invalid proposals persist with `status:"invalid"` and findings, the valid one persists as `proposed` with ref and fingerprint, and a full-tree Markdown byte snapshot is unchanged apart from `proposals.json`

#### Scenario: Apply-proposal routes only through governed leaves

- **WHEN** a valid `compilation` proposal is applied with a matching `expected_fingerprint` and a `why`
- **THEN** the note is created through the `remember` leaf with its `sources`, and the log entry carries the approver's `why`

#### Scenario: Apply-proposal requires fingerprint and why and refuses drift

- **WHEN** `apply-proposal` is called without `expected_fingerprint` or without `why`, or a bound source's content hash changed since submission
- **THEN** it is refused (missing required inputs, or `REVIEW_ITEM_CHANGED` on a changed binding) and writes nothing

### Requirement: Proposals surface through the existing review verbs

Adoption proposals SHALL be namespaced as `exomem://review/adoption/<id>` and SHALL never resolve to or from attention, activation, or relation items. `review_memory(mode="adoption")` SHALL list open proposals grouped per run with effective state computed from the existing review-state store; `triage_memory` SHALL accept adoption refs for `dismiss`/`snooze`/`reopen` keyed by `review_id:fingerprint`; and `review_item_context` SHALL return a bounded adoption context pack including a live binding check. A dismissed proposal whose bound content later changes SHALL resurface because its fingerprint changed.

#### Scenario: Dismissed proposal resurfaces when its binding changes

- **WHEN** an adoption proposal is dismissed via `triage_memory` and later a bound source is edited so the fingerprint changes
- **THEN** the proposal is absent from `review_memory(mode="adoption")` while unchanged and reappears open after the change

#### Scenario: Adoption refs stay isolated from other review kinds

- **WHEN** an adoption ref is passed to `triage_memory`
- **THEN** it resolves only the matching adoption proposal and never an attention, activation, or relation item

### Requirement: First-question handoff on finish

`adoption_studio(action="finish")` SHALL be allowed from `applied` and `partial`, run a deterministic recall check (keyword `find` over the largest imported text title, or the largest artifact title when no text item exists, counting a hit only on the exact target path) producing `recall_check = {query, ok, hits}`, optionally write a run manifest under `Knowledge Base/_Adoption/`, and set phase `done`. When the recall check finds the target page, `finish` SHALL return a `first_question` referencing that title with a ready-to-run search route. When the recall check is pending or failed, or the search answered without the target page, `finish` SHALL NOT return a `first_question` or its route; it SHALL return `indexing` with the recall check's state (`pending`, `failed` or `missed`) and the recall sample's sampled, found, missed, pending and failed counts. A recall check that the search answered without the target page SHALL name a reconcile route. Every route that `finish` returns, and that a later `status` returns from the stored finish, SHALL name a tool and arguments that the surface serving that call lists. A stored route that the serving surface cannot spell SHALL be returned as stored, and SHALL NOT fail the call. `finish` SHALL also return `coverage`: outcome counts by status and code; skipped hidden folders and junk counted by reason with file counts; for artifact items, extraction states counted as done, pending, engine disabled, failed, or unknown; resolved and unresolved link counts; and a recall sample of up to ten applied items spread over the collection's top-level folders in a fixed order, counting a hit only on the exact target path, reported as found over sampled. A pending or unknown extraction SHALL never be reported as done. Open proposals SHALL NOT block finish; there is no engine timer or background thread. `status`/`finish` SHALL include a `handoff` block carrying `prompt_text` and deterministic `links`.

#### Scenario: Finish proves recall and offers the first question

- **WHEN** `finish` runs on a run with applied imports
- **THEN** `recall_check.ok` is true because an imported target appears in the keyword hits, `first_question` references the imported title with a search route that the serving surface lists, and the phase becomes `done`
- **AND** any run manifest is written only under `Knowledge Base/_Adoption/`

#### Scenario: Finish reports coverage honestly

- **WHEN** `finish` runs on a run whose applied items include an image waiting for extraction and a note with one unresolved link
- **THEN** `coverage` counts the image as pending and the link as unresolved
- **AND** the recall sample reports how many sampled items it found out of how many it sampled

#### Scenario: A finished run names the tools of the surface that reads it

- **WHEN** a run finishes on one surface with a recall check that the search answered without the target page, and `status` later reads the run on a surface that spells tools differently
- **THEN** each answer names the reconcile route the way the surface serving that call spells it

#### Scenario: Finish withholds the first question while the pages are not searchable

- **WHEN** `finish` runs while the search index has not caught up with the imported pages
- **THEN** it returns no `first_question` and no route
- **AND** it returns `indexing` with the state `pending` and the recall sample's counts, and the phase becomes `done`

### Requirement: Originals are never modified

Across every action and every failure mode, adoption SHALL never rewrite, move, or delete an original file. Imports are copies into `Knowledge Base/Sources/Imported/` or, for a classified item, into its kind's Source directory, carrying provenance; an artifact import copies the original bytes. Scans, selection, and preview write nothing outside the run object; cancellation, budget stops and partial/failed apply leave already-copied Sources intact and originals untouched.

#### Scenario: Originals are byte-identical after any outcome

- **WHEN** a run proceeds through scan, select, plan, a partially-failing apply, a budget stop, a retry, and a cancel attempt
- **THEN** every original file is byte-identical to its pre-run bytes at every step
- **AND** no original is moved or deleted by any action

### Requirement: Work items include semantic-unit context packs

`adoption_studio(action="work-item")` SHALL include, for each bound source it returns, the source's semantic unit context pack (the same pack surface `context-packs` defines), bounded by the work item's existing caps. Pack inclusion SHALL be read-only and deterministic; when a source has no units, the row SHALL say so explicitly rather than omitting the field.

#### Scenario: Bound sources carry their unit packs

- **WHEN** `work-item` is called on a run with applied sources that have semantic units
- **THEN** each source row includes a `semantic_units` pack (units, kinds, bounded excerpts) alongside the raw excerpt
- **AND** the response stays within the work item's server-clamped size bounds

#### Scenario: Sources without units are explicit

- **WHEN** a bound source has no semantic units
- **THEN** the source row carries an explicit empty pack marker, never a silently missing field

### Requirement: Proposals are contract-validated at submission

`adoption_studio(action="propose")` SHALL run the semantic write contract's creation validation for `compilation` and `supersession` payloads at submission time and record the outcome on the proposal as `contract_findings`. Blocking findings SHALL NOT invalidate the proposal by themselves (relation-review findings are resolvable at apply via the reviewed-none flow); non-review blockers SHALL mark the proposal `invalid` with the findings attached.

#### Scenario: Reviewable findings ride the proposal record

- **WHEN** an agent submits a compilation whose content passes validation except a missing relation disposition
- **THEN** the proposal is recorded `proposed` with `contract_findings` naming the relation-review requirement
- **AND** the review queue item carries those findings

#### Scenario: Non-review blockers invalidate at submission

- **WHEN** a submitted compilation has a blocking contract finding that no reviewed disposition can clear
- **THEN** the proposal is recorded `invalid` with the findings attached and can never be applied

### Requirement: Reviewed-none apply flow is the governed path

`adoption_studio(action="apply-proposal")` for compilation, supersession, and reconciliation-replace SHALL commit through the two-phase governed creation: validate to bind a draft, then commit with `relation_disposition="reviewed_none"`, `relation_review_hash` bound to the validated draft, and the approver's `why` as the relation review reason — whenever the contract requires an explicit relation review. Pages committed this way SHALL resurface through the relation-debt queue.

#### Scenario: Approval rationale rides the governed write

- **WHEN** a reviewer approves a compilation proposal whose content carries no typed relation
- **THEN** the created page records a reviewed-none disposition whose review reason is the approver's `why`
- **AND** the page appears in the relation-debt queue on its normal schedule

### Requirement: Studio surfaces contract findings before approval

The Studio proposal detail SHALL render the proposal's `contract_findings` and, when approval would record a reviewed-none disposition, state that consequence in plain language before the approve control. The Studio SHALL NOT enable approval while the proposal is `invalid`.

#### Scenario: Reviewer sees findings and the reviewed-none consequence

- **WHEN** a reviewer opens a proposal whose findings require a relation review
- **THEN** the detail shows the findings and states that approving records "reviewed, no typed relation yet" and the page will resurface for relation review
- **AND** the approve control is enabled

#### Scenario: Invalid proposals cannot be approved from the Studio

- **WHEN** a reviewer opens an `invalid` proposal
- **THEN** the findings are shown and the approve control is absent or disabled

### Requirement: Cloud staged imports adopt through the local engine

On Exomem Cloud, an `adopt` import SHALL land as RAW files under the vault-relative staging directory `_Imports/<import_id>/`, outside `Knowledge Base/` so the engine treats them as legacy input. The Cloud import job SHALL unpack and validate the archive before the folder appears there, with its member, path and size checks. `adoption_studio(action="start")` SHALL accept `path` pointing at that staging directory and scan it with the identical engine used locally. A local run SHALL scan a folder inside the vault in place, and SHALL stage only a folder outside the vault, through `exomem import`, into the same layout.

#### Scenario: A staged Cloud import adopts through the local engine

- **WHEN** an `adopt` import has finished and its files are in `_Imports/<import_id>/`
- **THEN** `adoption_studio(start, path="_Imports/<import_id>")` scans the staged files through the same engine as a local run
- **AND** applying the run imports them as Sources without modifying or replacing existing notes

#### Scenario: A folder inside the vault is not staged

- **WHEN** a local run starts on a folder inside the vault and outside `Knowledge Base/`
- **THEN** the engine scans it in place and creates no `_Imports/` copy

### Requirement: Own notes adopt as governed draft notes

A `select` folder rule SHALL accept `adopt_as` with the values `source` (the default) and `note`. A `note` rule SHALL name a `note_type` that the note-type registry holds as a compiled type, and MAY name the `project` or `domain` that the type's destination needs. `select` SHALL refuse an unregistered note type, or a type the note leaf cannot place, with a coded error and no selection change. The rule SHALL be part of the selection identity. The server SHALL NOT infer whether a file is an own note from its words or name.

For an own-note item, `plan` SHALL preview the Source copy exactly as for a `source` item and SHALL also preview a note target, title and front matter. The note body SHALL be the original note body after its front matter, unchanged, followed by the generated `## Links` section that a Source carries; its title and aliases SHALL come from the parsed front matter, its title is the front matter's `title` when it has one, and its tags SHALL be the item's planned tags: the front-matter tags followed by the body's inline `#tags` outside code. The note's `sources:` SHALL cite the item's Source copy, and the note SHALL carry the item's `import_collection` and `collection_path`. A link from an own note to another own-note item SHALL resolve to that item's planned note; any other resolved link SHALL resolve as it does for Sources. The note target SHALL be part of the planned actions hashed into `plan_id`.

`apply` SHALL commit each chunk's Sources as for `source` items, then create each own-note item's note with status `draft` through the governed two-phase note creation, recording the note's outcome in the run object with its commit. The server SHALL validate each note and bind it to its own draft token one at a time, and SHALL commit the notes of a chunk that pass in canonical batches with one Recent-activity bullet and one log entry per note. A call's first batch SHALL hold as many of the chunk's notes as fit in half the time that the call has left, priced at the time per made note that the run recorded, and at least one note; when the run has recorded no price, or recorded it more than five minutes before, the first batch SHALL hold one note. After that first batch, a call that has made no note SHALL create one note at a time. Once a call has made a note, a batch SHALL hold as many of the chunk's notes as fit in the time that the call has left, priced at the dearest time per made note that the call has seen, and the run SHALL record that price for its next call. A refused note SHALL NOT lower that price. A batch that refuses before it writes SHALL fall back to creating each of its notes alone, so that each item receives the outcome that it receives alone. Before each of those notes, except on a call's first note, the call SHALL check that one more note fits in the time that it has left at the price that sized the batch. A note that does not fit SHALL keep `source-applied` and SHALL be owed to the continuation; it SHALL NOT fail. A batch that is written SHALL NOT fall back: each of its notes SHALL be created, and a note whose own step after the write failed SHALL report that error, as it does when the note is created alone. An own-note item SHALL be complete only when both its Source and its note exist. An item whose Source exists and whose note is still owed SHALL report the outcome `source-applied`, and progress SHALL count it as remaining, not as applied. The identity check SHALL find a note that an earlier run, a retry or a crashed apply created for the same collection path and record it as `already-applied` instead of creating another. An occupied note target SHALL fail the item with `TARGET_OCCUPIED`. For an item whose original changed since an earlier import, `plan` SHALL record the earlier note as `previous_note`, and `apply` SHALL create only the new Source.

Own-note creation SHALL only create pages that did not exist; it SHALL NOT edit, move or delete an existing page. The plan confirmation that `apply` binds to `plan_id` SHALL be the only confirmation the import needs.

#### Scenario: A folder of own notes becomes draft notes with lossless Sources

- **WHEN** a collection's `Journal/` folder is selected with `adopt_as: note` and a registered `note_type`, and its `Exports/` folder is selected with no rule, and `apply` runs to completion
- **THEN** each journal file has a Source whose fenced capture hashes to its `original_sha256` and a draft note whose body is the original body and whose `sources:` cites that Source
- **AND** each export file has a Source and no note
- **AND** every original is byte-identical

#### Scenario: Links between own notes point at notes

- **WHEN** an own note links to a second own note and embeds an image from the collection
- **THEN** the first note's link resolves to the second item's note and the embed resolves to the image's Source

#### Scenario: A re-run creates no second note

- **WHEN** the same collection is staged again unchanged and planned and applied
- **THEN** every own-note item records `already-applied` with its earlier Source and note, and no page is created

#### Scenario: An unregistered note type is refused

- **WHEN** `select` receives a `note` rule whose `note_type` the registry does not hold
- **THEN** it refuses with a coded error and the selection is unchanged

#### Scenario: A budget stop between notes resumes

- **WHEN** `apply` reaches its request budget after committing a chunk's Sources and some of its notes
- **THEN** it returns a continuation, and the next call creates only the remaining notes

#### Scenario: A chunk of own notes commits as one batch

- **WHEN** `apply` creates the notes of a chunk whose Sources are committed, no earlier call of the run has made a note, and the call has room for every note
- **THEN** the call times its first note alone, the other notes commit as one canonical batch, and each note has one Recent-activity bullet and one log entry
- **AND** a note whose target another writer took fails with `TARGET_OCCUPIED` and the other notes commit

#### Scenario: A continuation prices its first batch on the call before

- **WHEN** a call made and timed notes and returned a continuation, and each note costs a fixed time
- **THEN** the next call's first batch holds as many notes as fit in half its time at the recorded price, more than one
- **AND** no call runs past its budget less its delivery reserve

#### Scenario: A continuation whose notes cost more stays inside its budget

- **WHEN** a call made and timed notes, and each note of the next call costs half as much again
- **THEN** no call runs past its budget less its delivery reserve

#### Scenario: A continuation after a long pause times a note again

- **WHEN** the run recorded its price more than five minutes before the next call
- **THEN** that call's first batch holds one note

#### Scenario: A quick refusal does not price the next batch

- **WHEN** the run has recorded no price, a call's first note is refused at once, and each made note costs a fixed time
- **THEN** the call makes its next note alone before it commits a batch
- **AND** no call runs past its budget less its delivery reserve

#### Scenario: A refused batch falls back to one commit per note

- **WHEN** a chunk's batch refuses before it writes
- **THEN** the notes of the batch are created alone and every item that the fallback reaches receives the outcome that it receives alone

#### Scenario: A refused batch makes notes alone only while the call has time

- **WHEN** a chunk's batch refuses before it writes and the call has time to make only some of its notes alone
- **THEN** the call makes those notes alone, stops, and returns a continuation
- **AND** each note that it did not reach keeps `source-applied`, is not failed, and is made by a later call

#### Scenario: A failure after the batch is written

- **WHEN** a step after the batch's write fails for one note of the chunk
- **THEN** every other note is created and that note reports the error
- **AND** no note of the chunk is created a second time

#### Scenario: The write fails after its commit point

- **WHEN** the batch's write fails after its commit point
- **THEN** no note of the chunk is created a second time
- **AND** the identity check records each note of the batch as `already-applied`

### Requirement: Media apply acknowledges durable custody without joining derived work

When `EXOMEM_FAST_DURABLE_ACK` is absent, `adoption_studio(action="apply")` SHALL use the existing durable derived batches. It SHALL commit the imported bytes and sidecar, and persist an admitted extraction job before acknowledging custody. It SHALL publish governed pending visibility before returning and SHALL report unfinished derived work as pending. It SHALL NOT wait for graph and index fan-out to finish. The existing drain SHALL retain ownership of that work until convergence.

An explicit flag value other than `1` SHALL restore synchronous fan-out. The flag's global `1` behavior and other mutations' defaults SHALL remain unchanged. Bulk apply SHALL retain its request budget and continuation protocol for canonical writes.

Both chunk and individual-note pacing SHALL leave headroom for mandatory custody proof and pending publication. When the acknowledgement observation budget expires, the reply SHALL report unproven work as pending without scanning the remaining component states. It SHALL preserve observed completions, failures and diagnostics, and retain any applicable stable advisory reference. Operational checkpoints SHALL NOT synchronously drain existing graph debt during the durable acknowledgement session.

Finish SHALL distinguish confirmed recall results from incomplete or failed queries. An absent target in an incomplete query SHALL remain pending, and a failed query SHALL remain unknown. Only a complete query SHALL establish a miss. Coverage SHALL retain confirmed hits and report how many sampled queries remain unevaluated. Ordinary pending convergence SHALL NOT produce a maintenance recommendation.

#### Scenario: A media import returns while graph work is slow

- **WHEN** default apply imports admitted media and graph or index fan-out cannot finish before the reply
- **THEN** the original and copied bytes, the sidecar and extraction job are durable, and governed recall can read the pending Source
- **AND** the terminal reports derived work as pending, exact retry replays without another page or job, and the drain can complete the work

#### Scenario: An operator restores synchronous fan-out

- **WHEN** `EXOMEM_FAST_DURABLE_ACK=0` is set and a media import applies
- **THEN** the call uses the previous synchronous fan-out path

#### Scenario: An import has many draft notes and existing graph debt

- **WHEN** default apply needs a continuation to leave time for mandatory custody
- **THEN** it returns that continuation within its request budget and keeps committed items recoverable
- **AND** operational checkpoints preserve existing graph debt for the durable owner
- **AND** an expired component observation budget leaves unread required work pending and preserves exact replay

#### Scenario: A component fails before the observation budget expires

- **WHEN** acknowledgement observes a component failure and then exhausts its budget before reading every component
- **THEN** the reply retains that failure and its diagnostic, leaves unread required work pending, and excludes observed completions from unfinished work

#### Scenario: Finish checks recall before a large import has converged

- **WHEN** the pending overlay cannot hydrate every imported page and recall returns an incomplete result
- **THEN** finish reports unverified targets as pending, preserves confirmed hits, and reports unknown counts instead of zero hits or confirmed misses
- **AND** the existing background worker retains responsibility for convergence

### Requirement: A folder outside the vault imports through local staging

`adoption_studio start` SHALL refuse a `path` that is absolute, or that climbs out of the vault by `..`, with `IMPORT_PATH_OUTSIDE_VAULT`, and the message SHALL name `exomem import <folder>`. The check SHALL read the path as text and SHALL NOT resolve it on the filesystem. A path that escapes through a symbolic link inside the vault SHALL get the overview resolver's `INVALID_PATH`.

The `exomem import <folder>` command SHALL enumerate the folder without following symbolic links, and SHALL select files by these rules:

- A hidden entry (a name that starts with a dot, or the Windows hidden attribute), at any depth, SHALL be left behind unless the user passes `--include-hidden`.
- The `.gitignore` files inside the folder SHALL apply, with git's precedence, unless the user passes `--no-gitignore`. The command SHALL NOT hard-code a folder name to leave behind.
- A symbolic link or a Windows junction at any depth SHALL be left behind and never followed. A special file and an unreadable file SHALL be left behind with their own reasons.

Before it copies, the command SHALL report what it leaves behind, with the count and bytes under each reason, and SHALL report the selected file count and bytes against the free space of the vault's filesystem. It SHALL refuse before copying, with the measured bytes and the free space, when the copy plus a reserve does not fit. The limits the adoption engine applies after staging SHALL be warnings, not refusals. Otherwise it SHALL copy each selected regular file into `_Imports/<import_id>/<folder name>/`, streaming, record a manifest of relative path, size and SHA-256, re-hash every copy, and report progress while copying. Every entry left behind SHALL get a per-path code in the manifest. The command SHALL never modify the original folder, and the folder's name SHALL be the collection label. A file that changed while it was read, could not be read, or was refused by the disk SHALL be left out with a code and SHALL keep the import open: the command SHALL exit with an error and say that the same command run again retries only those files under the same import id. A file that the vault refuses because of its own name or path SHALL be left out with the vault's code and SHALL NOT keep the import open: the import SHALL finish, and the report SHALL give the count of such files. An interrupted or incomplete copy SHALL resume from its manifest under the same import id without copying a verified file again. On a resume, a staged file that the folder no longer selects SHALL be removed and recorded in the manifest, and a staged file that changed after it was verified SHALL be copied again. The command SHALL name an unfinished import made with other options and SHALL NOT resume it, and SHALL NOT let two runs write the same import at once.

When the import finishes, the command SHALL end by reporting the bytes it staged, stating that the staged folder is a second copy of the data on the disk until it is discarded, naming the discard route that exists, and printing the `adoption_studio start` path. An import that stays open SHALL also print that path, as the way to adopt what is staged so far.

#### Scenario: A local folder is staged and adopted

- **WHEN** `exomem import ~/Notes` runs for a folder outside the vault and adoption then starts on the printed path
- **THEN** the staged files' hashes equal the originals', the manifest accounts for every entry, and the collection label is the folder's name

#### Scenario: Hidden entries, ignored files and links stay behind and are reported

- **WHEN** the folder holds a hidden folder, a file that its `.gitignore` names, and a symbolic link
- **THEN** none of them is copied, the report before the copy counts each under its reason with bytes, and the manifest gives each a code

#### Scenario: A user opts back in

- **WHEN** the user passes `--include-hidden` or `--no-gitignore`
- **THEN** the entries of that reason are staged like the others, and the printed `start` path asks adoption to include hidden files when hidden entries were staged

#### Scenario: A file that cannot be copied keeps the import open

- **WHEN** a selected file changes while the command copies it
- **THEN** the file is not staged torn, the manifest gives it a code, the command exits with an error and names the rerun, and the same command run again copies only that file under the same import id

#### Scenario: A file the vault refuses does not hold the import open

- **WHEN** a selected file has a name that the vault never accepts
- **THEN** the manifest records the file as left out with the vault's code, the import finishes, the report counts the file, and the command prints the `start` path

#### Scenario: A file the disk refuses keeps the import open

- **WHEN** the disk refuses to store a selected file and the other files are staged
- **THEN** the manifest records the file as left out with a code, the command exits with an error and names the rerun, and the same command run again copies only that file under the same import id

#### Scenario: A resume removes what the folder no longer holds

- **WHEN** a file staged by an interrupted run is deleted from the folder before the rerun
- **THEN** the rerun removes the staged file, and the manifest records the removal

#### Scenario: A folder too large for the disk is refused before copying

- **WHEN** the folder's bytes exceed the vault filesystem's free space
- **THEN** the command refuses with the measured bytes and the free space, and copies nothing

#### Scenario: The command names the second copy

- **WHEN** staging finishes
- **THEN** the report gives the staged bytes, says that they duplicate the original until discarded, and names the discard route

#### Scenario: An outside path given to start is refused with the route

- **WHEN** `adoption_studio start` receives the absolute path of a folder outside the vault
- **THEN** it refuses with `IMPORT_PATH_OUTSIDE_VAULT` and names `exomem import`

### Requirement: A Taken Name Gets The Next Free Name And No Page Is Replaced

At plan time the system SHALL give each item a page name, and for an artifact an artifact name, that no file in the target folder holds and no earlier item of the plan holds, comparing names without letter case. In a plan of an unrestricted caller, a name that is taken SHALL get the suffix `-2`, then `-3`, and so on. Adoption SHALL NOT replace or edit a page that exists.

#### Scenario: A planned name is already a page

- **WHEN** the target folder already holds a page with the name that an item would take
- **THEN** the item plans the next free name with the `-2` suffix
- **AND** the existing page keeps its bytes

#### Scenario: Two items of one plan take one name

- **WHEN** two selected notes carry the same title
- **THEN** the first plans the plain name and the second plans the name with the `-2` suffix

### Requirement: A Restricted Caller Plans Names That End With An Identity

In a plan that a restricted caller makes, each page name and each artifact name SHALL end with a suffix from an identity that the plan mints, whether or not the plain name is taken. The plan SHALL record the identity of a note that takes such a name, and the apply SHALL write the note under the planned name with that identity, whoever applies the plan.

#### Scenario: A restricted caller plans an import and the owner applies it

- **GIVEN** a restricted caller made a plan that imports a file as a note
- **WHEN** the owner applies the plan
- **THEN** the page of the file and the note have the names that the plan shows, each with a suffix from an identity
- **AND** the names are the same whether or not a page withheld from the restricted caller holds the plain name

### Requirement: A Name The Vault Cannot Keep Is Refused As An Unsafe Path

The system SHALL refuse at plan time an original whose name the vault cannot keep on every platform, with the code `INVALID_PATH`. A backslash in a name, and a folder or file name that ends with a space or a dot, SHALL be refused. The refusal SHALL name the original and SHALL NOT use `NOT_FOUND`, and the other originals of the plan SHALL import.

#### Scenario: A name with a backslash

- **WHEN** a selected file's name holds a backslash
- **THEN** the plan skips it with `INVALID_PATH`
- **AND** the other selected files are planned and import

#### Scenario: A folder name that ends with a space

- **WHEN** a selected file sits in a folder whose name ends with a space
- **THEN** the plan skips it with `INVALID_PATH`

### Requirement: A Text Original That Is Not UTF-8 Is An Artifact With Searchable Text

An original that reads as text but is not valid UTF-8 SHALL import as an artifact with its exact bytes. An original with the suffix `.md` SHALL be stored with the suffix `.md.txt`, outside the graph input set, so that its text is extracted and searchable.

#### Scenario: A Latin-1 Markdown note

- **WHEN** a selected `.md` file holds Latin-1 text that is not valid UTF-8
- **THEN** the item imports as an artifact whose bytes equal the original
- **AND** the artifact name ends with `.md.txt` and has the text extraction kind
- **AND** its Source page keeps the import provenance (`imported_from`, `original_sha256`) after the extraction request

### Requirement: Bounded public run status

Public run status SHALL default to a summary with run revision, phase, plan identity, aggregate counts and continuation. Inventory, selection, plan and outcome details SHALL use bounded pages with offset, limit, total and next offset. Pages SHALL bind to one run revision, expose truncation or omission, and never embed original content. Status SHALL remain read-only. The internal browser view SHALL retain its full document.

An explicit `view="full"` SHALL retain the previous full document for browser compatibility and SHALL be exempt from the summary and page bounds.

#### Scenario: An agent inspects a large interrupted run

- **WHEN** public status reads a run with thousands of inventory, plan and outcome rows
- **THEN** the default reply fits the summary byte limit and reports the persisted aggregate counts and available continuation
- **AND** it does not embed the inventory, selected-path list, plan items or outcomes

#### Scenario: An agent pages through a stable run

- **WHEN** an agent requests each next page with the returned revision
- **THEN** every row in that view appears once in stable order within the page limits
- **AND** the final page has no next offset

#### Scenario: The run changes between pages

- **WHEN** an agent requests a page with an earlier run revision
- **THEN** status returns a stale-page diagnostic without modifying the run

#### Scenario: One metadata row exceeds the page byte limit

- **WHEN** a requested row cannot fit within one page
- **THEN** the page explicitly identifies its omission, advances the offset and retains truthful totals
- **AND** the reply stays bounded instead of trapping the caller on that row

### Requirement: One call files a folder

`adoption_studio` SHALL accept the action `file`, public as `import_memory` with operation kind `file`. It SHALL take the staged folder `_Imports/<id>` as `path`, an optional `collection` and an optional `continuation`, and SHALL refuse any other folder with `IMPORT_REQUEST_INVALID`. Each call SHALL run the existing `start`, `select`, `plan`, `apply` and `finish` functions, chosen from the saved phase of the newest unfinished page, and SHALL write nothing that those functions do not write. A call SHALL file every page of the folder when the agent repeats it with the `continuation` it returns.

A call SHALL carry on the scan of the run that issued its `continuation`; when that scan is done, the call SHALL carry on as a call with only the `path` does. A call with only a `path` SHALL carry on the newest run of that path that has a step left, else the newest run of that path, and SHALL NOT start a second run. Such a call on a finished import SHALL answer `done` again, also when finishing removed the stage, while no staged file under the path is one that no page of the scan classified (`outside_run` in the residual). A hidden file SHALL NOT count, because a scan skips it, nor SHALL a file whose name is not UTF-8, because no run can record it. When such a file exists, the call SHALL start a new scan of the path under the import's collection and `consume` choice, and the `filing_done` that `adoption_studio status` reports SHALL follow the same rule. A `continuation` that no `file` call issued, or that belongs to another path or collection, SHALL be refused with `INVALID_CONTINUATION`. A call with only a `path` that names a `collection` other than the run's SHALL be refused with `IMPORT_REQUEST_INVALID`, and the reason SHALL name the run's collection. A page with nothing eligible SHALL be cancelled so that the scan reaches the next page.

A page whose planned files an `apply` limited by `only_paths` left without an outcome SHALL apply them before it retries or finishes. A page with failed files SHALL retry them once with `apply`. The page SHALL then finish, or be cancelled when every file failed, and the scan SHALL go on to the next page. The failed files SHALL stay counted in `progress.failed` and listed in the residual. A `file` call SHALL stop only for free space, an unresolved recovery or an error.

The reply SHALL carry `run_id`, `collection`, `filing`, `progress`, `summary`, `person` and, while a continuation exists, `continuation`. `filing` SHALL be `working`, `stopped` or `done`. A stopped reply SHALL carry `stop` with a code and a reason. `progress` SHALL count the whole import, every page of every scan of the path with each file's newest outcome, and SHALL carry the newest page's position: its number, its phase and the files planned so far. `progress.skipped_duplicates` SHALL count each file whose newest outcome records that an existing Source already held its bytes, and that file SHALL NOT count as filed, failed or left. A file whose Source a page of the import stored SHALL stay counted as filed when a later scan meets that Source again. `summary` SHALL state only the filed, skipped duplicate, failed and left counts of the whole import, and SHALL name the skipped duplicates only when there are some. Only a `done` reply SHALL carry `filed`, which holds the stage's residual as the stage is when the reply is built and, under `last_finished_page` with that page's number, what the last `finish` verified about that page alone. A `done` reply SHALL NOT present one page's coverage as the import's. A `working` reply and a stopped space reply SHALL carry a fresh `continuation` each time. The outcome sentence of a `file` call SHALL NOT say that files were saved.

A chunk that does not fit the free space SHALL stop the reply with the apply stop and a `free_space` need for the person. An error after a run exists SHALL stop the reply with that error's code and SHALL keep the committed work in `progress`. A `done` reply SHALL list in `person` the review and discard that the residual calls for. The step actions SHALL keep their behavior.

#### Scenario: An agent files a multi-page folder by repeating one call

- **WHEN** an agent calls `file` on a staged folder of several pages and repeats it with each returned `continuation` until `filing` is not `working`
- **THEN** every eligible file is filed once, the last reply reports `filing` `done` with `progress.failed` 0 and the last `finish` result under `filed.last_finished_page`, and no reply carries a plan id or a page cursor

#### Scenario: A folder with identical files reaches done

- **WHEN** an agent files a staged folder that holds identical files with `file` alone, and then files a second stage of the same files under another collection
- **THEN** both imports reach `done`, each distinct content is stored once, and each reply counts the files it did not store again under `progress.skipped_duplicates` and in `summary`, not as filed, failed or left

#### Scenario: A call with only the path carries on

- **WHEN** a first `file` call is repeated with only the `path`, or a step-path run of that folder is unfinished
- **THEN** the call carries on the newest unfinished run and starts no second run

#### Scenario: A page whose files fail does not stop the import

- **WHEN** files on one page fail to file, and still fail when that page retries them once
- **THEN** the later pages are filed, the last reply reports `filing` `done`, and `progress.failed`, `summary` and the residual count the failed files

#### Scenario: A call with only the path after done answers done

- **WHEN** an import is done, with or without a residual, no file came into its stage after its scan, and a `file` call names only its `path`
- **THEN** the call answers `done` with the same counts and starts no run

#### Scenario: A file staged after done is filed

- **WHEN** an import is done, a rerun of a local import or a person puts a file in its stage, and a `file` call names only its `path`
- **THEN** the call starts a new scan under the import's collection, files that file, and files no file twice

#### Scenario: A hidden file staged after done starts no scan

- **WHEN** an import is done, a hidden file appears in its stage, and a `file` call names only its `path`
- **THEN** the call answers `done`, starts no run, and its residual lists the hidden file as `outside_run`

#### Scenario: A page that an apply of some files left is filed whole

- **WHEN** a step-path `apply` with `only_paths` leaves planned files of a page without an outcome, and a `file` call carries on that page
- **THEN** the call applies those files before it finishes the page, and every planned file is filed

#### Scenario: The done reply keeps page coverage apart from the import's totals

- **WHEN** an import of three pages is done and its last page finished nothing
- **THEN** `progress` and `summary` count every page, and `filed.last_finished_page` names the page whose `finish` it reports

#### Scenario: A call with only the path names another collection

- **WHEN** an import of a path runs as one collection and a call with only that path names another
- **THEN** the call fails with `IMPORT_REQUEST_INVALID`, its reason names the import's collection, and it files nothing

#### Scenario: A full volume stops the import and says what the person does

- **WHEN** the next chunk does not fit the free space
- **THEN** the reply reports `filing` `stopped` with the bytes needed and free, a `free_space` need and a `continuation`, and the files already filed stay reported

#### Scenario: A foreign continuation is refused

- **WHEN** a call passes a `continuation` from another path or collection
- **THEN** the call fails with `INVALID_CONTINUATION` and files nothing

### Requirement: A staged folder may arrive as an uploaded archive

The action `file`, public as `import_memory` with operation kind `file` and as `manage_memory` `imports.file`, SHALL accept `upload` as an alternative to `path`. `upload` SHALL be the token that `upload_files` returned for the lane `import`. A call that names both `upload` and `path` SHALL be refused with `IMPORT_REQUEST_INVALID`. The first call with an `upload` SHALL unpack the held plain tar, gzip tar or zip into a new `_Imports/<id>`, write the stage record that `exomem import` writes, and then file that stage exactly as `file` files a `path`. Its reply, and every later reply to a call that names an `upload`, SHALL carry the stage's `path`.

The stage's `<id>` SHALL derive from the upload, so that a call repeated with the same `upload` finds its stage, unpacks nothing again and starts no second run. A call with the stage's `path` SHALL carry on the same run. A call that repeats the `upload` after filing removed the stage SHALL answer as a call with the `path` alone does. A stage SHALL appear under its final name only when it is whole, and no refusal SHALL leave a stage, a hidden unpack folder or a file outside `_Imports` behind. The held archive SHALL be redeemed once and released when the stage is on disk.

The unpack SHALL choose the format from the archive's first bytes, never from its name, and SHALL read a zip only when the file starts with the zip's first entry. It SHALL refuse, with a coded refusal that names the member where one is at fault, a link, a hardlink, a device, a sparse entry, an absolute path, a `..` path, a path that resolves outside the stage, two paths that differ only in letter case, a name that is too long, holds control characters or that the volume cannot store, and a zip entry that is not stored or deflated. It SHALL refuse a compression other than gzip, and SHALL read a gzip file of several members as one stream under the same limit. It SHALL refuse an archive of more than 65,536 entries, an entry whose pax, long-name and sparse headers together hold more than 1 MiB, and one whose members unpack to more bytes than `EXOMEM_IMPORT_MAX_EXPANDED_BYTES` allows, counting the bytes it writes, and SHALL NOT inflate more than that and the headers' share. It SHALL stop reading a tar one record after its end-of-archive block. A refusal for a reason that the same bytes would meet again SHALL release the hold. When the volume cannot hold the archive within the import reserve, the call SHALL answer `filing` `stopped` with the code `INSUFFICIENT_SPACE` and a `free_space` need for the person, and SHALL keep the hold; the need SHALL say that the archive is still held only when it is, and otherwise tell the agent to send it again. A stage that no record vouches for SHALL carry a `discard` need that says its staged copies are kept. A call whose upload no session hold matches SHALL be refused with `IMPORT_UPLOAD_UNAVAILABLE`, which says to call `upload_files` again.

#### Scenario: An agent imports a folder it packed as a tar

- **WHEN** an agent calls `upload_files` with lane `import`, POSTs the tar to the returned URL, and repeats `imports.file` with the returned token and each `continuation` until `filing` is not `working`
- **THEN** every distinct file is filed once, `progress.skipped_duplicates` counts the files whose bytes repeat, and the reply names the stage `path`

#### Scenario: An agent imports a folder it packed as a zip

- **WHEN** the same journey sends a zip
- **THEN** the import reaches `done` with the same counts

#### Scenario: A repeated first call unpacks nothing again

- **WHEN** an agent repeats `imports.file` with the same `upload` under a new idempotency key, then with the `path` that the first reply named
- **THEN** each call carries on the same import, no second run starts and the archive is not unpacked a second time

#### Scenario: A plain tar that holds a zip imports every member

- **WHEN** an uncompressed tar's last member is a zip
- **THEN** every member of the tar is staged, and the zip is one more file of the folder

#### Scenario: An unsafe or oversized archive leaves no stage

- **WHEN** an archive holds a `..` path, an absolute path, a symlink, a hardlink, a device, two paths that differ only in letter case, a name the volume cannot store, more than 65,536 entries, or members that unpack past the cap
- **THEN** the call is refused with a code that names the member, nothing is left under `_Imports`, and a repeat of the call is refused with `IMPORT_UPLOAD_UNAVAILABLE`

#### Scenario: A compression with no output bound is refused

- **WHEN** the archive is a bzip2 or xz tar, or a zip with a member that is neither stored nor deflated
- **THEN** it is refused before it is decompressed, and nothing is left under `_Imports`

#### Scenario: A chain of headers is bounded as a whole

- **WHEN** an entry's headers are each under 1 MiB but their total is not, whether as a sparse map or as a run of extended headers
- **THEN** the unpack is refused before it holds them, and nothing is left under `_Imports`

#### Scenario: A gzip file of several members is one archive

- **WHEN** a gzip tar is written as several gzip members, one after another
- **THEN** every file of the tar is staged

#### Scenario: Padding after the end block is never read

- **WHEN** a gzip tar is followed, after its end-of-archive block, by a gigabyte of zeros
- **THEN** the unpack finishes without reading them

#### Scenario: A full volume stops the import and keeps the archive

- **WHEN** the volume cannot hold the archive within the import reserve
- **THEN** the reply is `filing` `stopped` with `INSUFFICIENT_SPACE`, and a repeat after room is made unpacks the same archive and files it

#### Scenario: Both an upload and a path

- **WHEN** a call names an `upload` and a `path`
- **THEN** it is refused with `IMPORT_REQUEST_INVALID` and nothing is unpacked

### Requirement: The cell finishes a registered import by itself

A serving cell SHALL run one import filer that drives the `file` action on each registered stage until filing is `done` or stops. A stage SHALL become registered when its series file states `"filing": "cell"` and it has staged members, or when any `file` call names it. The filer SHALL NOT run in the stdio runtime.

#### Scenario: A staged Cloud import is filed with no assistant

- **WHEN** a Cloud import's series file states `"filing": "cell"`, the import Job stages it and the cell starts
- **THEN** the filer files every eligible file with no `file` call from any client, and the filing record reaches `done`

#### Scenario: An agent's file call registers the stage

- **WHEN** an agent calls `file` once on a stage whose series file does not ask the cell to file
- **THEN** the cell finishes filing that stage without further calls

### Requirement: The filer carries on exactly once

On start, the filer SHALL carry on every registered stage whose filing record is not `done` or `discarded`, from its saved phase. Before each call it SHALL record the call's mutation identity and continuation, and after a crash it SHALL repeat that exact call under the same identity. It SHALL NOT start a second run of a stage. Its calls and foreground `file` calls on one stage SHALL take turns.

#### Scenario: The cell restarts during filing

- **WHEN** the cell restarts while the filer is working on a stage
- **THEN** the filer carries on that stage's run, repeats any call whose outcome is unknown under its recorded identity, and files each eligible file once

#### Scenario: The filer and an agent share a stage

- **WHEN** an agent calls `file` on a stage while the filer is working on it
- **THEN** the two calls run one after the other, and no second run of the stage starts

### Requirement: The filer parks a stopped import

A stop for free space, an unresolved recovery, a repeated busy answer or another error SHALL park the stage with its code and reason. A parked stage SHALL resume on a later `file` call or a restart, and a free-space stop SHALL also resume after a periodic space check finds room.

#### Scenario: Filing stops for free space

- **WHEN** a filer call stops for free space
- **THEN** the filing record shows `parked` with the free-space stop and its `person` need
- **AND** the filer resumes the stage after space is freed and the next space check or `file` call

### Requirement: A filing record answers status at constant cost

After each filer call the cell SHALL write one filing record per stage. `adoption_studio status` with the stage `path` and `view="filing"` SHALL return its `state`, `as_of`, `progress`, `stop`, `needs`, `person` and `rate` without reading runs, inventories or outcomes. `progress` SHALL carry `total`, `filed`, `skipped_duplicates`, `failed`, `left_out` and `remaining`. `state` SHALL be `working`, `parked`, `done` or `discarded`. The cell SHALL NOT state a time left.

#### Scenario: Home polls a large import

- **WHEN** a client reads the filing view of a stage with tens of thousands of files every few seconds
- **THEN** each read returns the latest record and its cost does not grow with the number of files or runs

#### Scenario: A stage that the filer has not seen

- **WHEN** a client reads the filing view of a stage with no filing record
- **THEN** the reply says `state` `unknown`, `progress` null and no `rate`, and reports no zero counts

#### Scenario: A stage with no manifest has no total

- **WHEN** the stage's receipt lists no members and a filer call has finished
- **THEN** `progress` carries the call's counts, `total` is null and `remaining` is null

### Requirement: A finished stage lists what it left out

A `done` filing view SHALL carry `left_out`: the number of left-out members by reason code, up to 100 of them as `{path, code}` in stable order, and `truncated` true when more exist. The filer SHALL read them once, when it sees `done`, and store them in the record. `progress.left_out` SHALL be that count, and `remaining` SHALL count each member once.

#### Scenario: A stage with hidden files finishes

- **WHEN** a stage with two hidden files and three eligible files is filed
- **THEN** the filing view says `done`, `left_out.by_reason` counts the two hidden files, `items` lists their paths and codes, and `progress.remaining` is 0

#### Scenario: Thousands of files are left out

- **WHEN** a stage leaves out more than 100 members
- **THEN** `left_out.items` lists 100 of them, `truncated` is true and `by_reason` counts all of them

### Requirement: A stop states what it needs

The filing view’s list of `needs` objects SHALL be empty unless `parked`. A space stop SHALL give `{need: "free_space", bytes}` for the next chunk and reserve, with `bytes: null` if unknown. An ended login SHALL give `{need: "login"}`. A read-only vault SHALL give `{need: "read_only"}`. The filer SHALL check it again at fixed intervals. For other automatic retries, the filer SHALL announce the retry and give no need. Other stops SHALL give `{need: "support"}`.

#### Scenario: Filing stops for lack of room

- **WHEN** the next chunk and the reserve do not fit the free space
- **THEN** `needs` holds `free_space` with the bytes that the volume must hold

#### Scenario: The cell serves read-only

- **WHEN** a filing call is refused with `VAULT_READ_ONLY` or `CLOUD_CELL_READ_ONLY`
- **THEN** `needs` holds `read_only`, the filer checks again on its own, and the stage is filed once the cell leaves read-only mode

#### Scenario: A stop that the cell retries by itself

- **WHEN** a stage is parked with `IMPORT_FILING_STALLED`
- **THEN** its reason says the cell will try again and `needs` is empty, so no one has to act

### Requirement: A rate covers filed work only

The filer SHALL sample the files filed when it registers a stage that nothing has filed, and after each call. The filing view SHALL omit `rate` until two samples exist and their window covers filed work, and SHALL NOT report 0.0 for a stage that filed work.

#### Scenario: A stage that one call filed

- **WHEN** a stage that the cell registered fresh is filed in one call
- **THEN** the filing view carries a `rate` above 0

#### Scenario: One sample is no window

- **WHEN** a foreground `file` call registered the stage and one filer call has finished
- **THEN** the filing view carries no `rate`

### Requirement: A file call with wait false registers without filing

`adoption_studio` `file` with `wait` false and the stage `path` SHALL register the stage with the filer under the caller's login, replacing an ended one. It SHALL make no `file` call in the request, SHALL NOT wait for a running filing call, and SHALL return the filing view. It SHALL refuse a login that the cell cannot replay, and a server with no filer.

#### Scenario: Home wakes a stage whose login ended

- **WHEN** a stage is `parked` with a `login` need and Home calls `file` with `wait` false from a valid login
- **THEN** the call returns the filing view as `working` with no `login` need, and the filer's thread files the stage

#### Scenario: A delegated session cannot register a stage

- **WHEN** a delegated authorization session calls `file` with `wait` false
- **THEN** the call refuses with `IMPORT_FILING_LOGIN_NOT_REPLAYABLE` and the stage stays unregistered

### Requirement: Imported Sources record the origin their uploader stated

When a stage's series file carries an `origin` envelope, filing SHALL write onto each Source of that stage every registered provenance field that has a value: the label, the device family, the browser family, and the member's modification time as an ISO time. A stage without an envelope SHALL get no provenance field. A provenance field SHALL NOT be used as a capture date.

#### Scenario: A phone upload records its origin

- **WHEN** a stage with origin label "Photos from my phone", device family `phone` and browser family `safari` is filed
- **THEN** each Source carries `origin_label`, `upload_device`, `upload_browser` and `file_modified`, beside its existing `imported_from` and `collection_path`

#### Scenario: An owner retires the device field

- **WHEN** the vault overlay retires the upload device entry and a stage with an origin envelope is filed
- **THEN** no Source of that stage carries `upload_device`, and the other provenance fields are written

#### Scenario: An older stage has no origin

- **WHEN** a stage whose series file has no `origin` is filed
- **THEN** its Sources carry no provenance field and no `file_modified`

### Requirement: An Import Apply Ends Its Call For A Waiting Interactive Write

`adoption_studio(action="apply")` and `import_memory` apply SHALL end their call between chunks when an interactive writer waits for the vault mutation boundary and the call has committed at least one chunk. The reply SHALL carry `progress`, the `continuation` of the next chunk and `stop_reason: interactive_write_waiting`. The call SHALL NOT release the boundary in the middle of a chunk or of a call, and a run SHALL NOT take a lease. The preparatory Source read MAY yield before any chunk commits. Once the chunk loop starts, a waiting writer SHALL NOT interrupt the first chunk. A call that stops for another reason SHALL NOT carry this `stop_reason`. A call passing the returned cursor SHALL commit only the remaining items, each once, as for a request-budget stop.

#### Scenario: An agent write arrives during an apply

- **WHEN** an apply runs over several chunks
- **AND** an interactive write, from the agent's own session or from the CLI, waits for the boundary while a chunk runs
- **THEN** the write commits once and is not refused `MUTATION_BUSY`
- **AND** the apply call returns the items committed so far, a `continuation` and `stop_reason: interactive_write_waiting`

#### Scenario: The next call finishes the import

- **WHEN** a call that stopped for a waiting write is followed by calls that pass each returned cursor
- **THEN** every planned item is applied exactly once
- **AND** the run becomes `applied` when every item has an outcome

#### Scenario: No writer waits

- **WHEN** no interactive writer waits during an apply
- **THEN** the call runs until its request budget or the end of the plan, as before
- **AND** the reply carries no `stop_reason`

### Requirement: Every Import Step Yields For A Waiting Interactive Write And Stops Starting Work Before It Is Overdue

`plan`, `finish` and each step of a `file` call SHALL end their call at the next item or step boundary when an interactive writer waits for the vault boundary and the call has handled one item or step. Each SHALL stop starting items once the room left to its hold under the overdue limit cannot cover the delivery reserve, whatever the request budget. A call that ends for a waiting writer SHALL carry `stop_reason: interactive_write_waiting`; the next call SHALL resume without repeating an item.

#### Scenario: An agent write arrives during a slow plan

- **WHEN** a `plan` call for a page runs over many items
- **AND** an interactive write, from the agent's own session or from the CLI, waits for the boundary while an item is planned
- **THEN** the write commits once and is not refused `MUTATION_BUSY`
- **AND** the plan call returns the progress so far, a `continuation` and `stop_reason: interactive_write_waiting`

#### Scenario: A second file call arrives during a slow plan

- **WHEN** a `file` call runs the `plan` step of a page and a second `file` call waits for the boundary
- **THEN** the second call is served and is not refused `MUTATION_BUSY`
- **AND** the first call returns `filing: working` with its continuation, and later calls plan each remaining item once

#### Scenario: A file call meets a waiting write between steps

- **WHEN** a `file` call has run one step and an interactive writer waits
- **THEN** the call returns `filing: working` before it starts the next step
- **AND** the next call carries on from the saved phase

#### Scenario: A later step reads no Source page without room

- **WHEN** a `plan` step that follows another step of its call has to read the earlier imports of a vault with many Sources that the process has not read
- **AND** an interactive writer waits, or the hold nears the overdue limit
- **THEN** the step ends before it plans an item, with a `continuation`, and the writer commits
- **AND** the next call carries on from the pages already read, and the plan covers every item once

#### Scenario: The first step of a call reads a floor of Source pages

- **WHEN** a `plan` or `apply` that opens its call has to read the Sources in full and its room is already spent
- **THEN** it reads 2,000 pages before it asks whether to stop, and then ends with a `continuation`
- **AND** each call moves that read on, so a call with no room still progresses

#### Scenario: An apply whose Sources seal broke ends its full read

- **WHEN** an `apply` has to read every Source page because a Source was filed after its plan
- **AND** an interactive writer waits during that read
- **THEN** the call ends before it files a chunk, with a `continuation` and `stop_reason: interactive_write_waiting`
- **AND** the next call carries on from the pages already read

#### Scenario: A finish call yields and resumes

- **WHEN** a `finish` call has removed some staged copies and an interactive writer waits, or its budget cannot cover the delivery reserve
- **THEN** the call returns with the run still in its phase, reports none of the copies it did not reach as unverified, and carries `stop_reason: interactive_write_waiting` or `call_budget_spent`
- **AND** a later `finish` removes the remaining copies, each once, and completes the run
- **AND** the recall check, the coverage and the manifest run only in a call that removed no copy

#### Scenario: A stopped finish or plan tells the step path to call it again

- **WHEN** a `finish` or a `plan` call on the step path ends before its end, for a waiting writer, the budget, or the removal of copies
- **THEN** the reply carries a `continuation`, a lead that says the step has not finished, and a next action to call it again
- **AND** an agent that repeats the action with each `continuation` reaches `phase: "done"` on `finish`, and a copy marked as staying is not read again

#### Scenario: Work that no step can split runs to its end

- **WHEN** a call is inside a piece of work that cannot stop part-way, such as the first summary of a stage
- **THEN** it runs to its end and the call ends after it, so the hold can pass the overdue limit by that piece's length
- **AND** the design lists each such piece with its cost

#### Scenario: No writer waits and no budget is bound

- **WHEN** no interactive writer waits during an import step and the call binds no request budget
- **THEN** the call stops starting items before its hold reaches the long-holder limit of the mutation lock
- **AND** the reply carries no `stop_reason: interactive_write_waiting`

#### Scenario: The cell's filer waits for a writer between calls

- **WHEN** the filer would immediately continue a working stage and an interactive writer in this or another process waits for the boundary
- **THEN** the filer waits while any interactive writer waits, subject to the foreground-priority cap and the progress share of the pass
- **AND** the filer's own wait for the boundary does not count as an interactive writer's, so an agent's `file` call or the owner's write does not end early for it

### Requirement: Each Call Of An Import Step Moves Its Page On

An item loop of `plan`, of the removal of staged copies in `finish`, and of the reading of an app export SHALL work for a turn of at least one second before a waiting interactive writer ends its call, unless the call's budget is spent. Two callers that file one stage SHALL each move its page on in every call, and the stage SHALL reach its end.

#### Scenario: Two agents file one stage

- **WHEN** two agents call `file` on one stage and each call finds the other waiting
- **THEN** each call plans at least a turn of items and the page is planned in a bounded number of calls

### Requirement: A Finish That Removed Staged Copies Leaves Its Checks To The Next Call

`finish` SHALL run its recall check, coverage, residual and manifest only in a call that removed no staged copy. If a writer or the budget interrupts removals, the next call SHALL resume them. A call that removes copies and completes the removal pass SHALL keep the phase and return `stop_reason: finish_check_next_call`. The next call SHALL run the checks.

#### Scenario: The removals and the checks take two calls

- **WHEN** a `finish` call removes the last staged copies and completes the removal pass
- **THEN** it returns `stop_reason: finish_check_next_call` and no recall check
- **AND** the next `finish` call runs the checks with the hold's whole room and completes the run

### Requirement: A Finish Starts A Search Only Within Its Room

`finish` SHALL start the recall check and each search of its recall sample only while its budget covers the delivery reserve. It SHALL end the sample at the first search that the index cannot answer yet, and it SHALL report a search that the index cannot answer yet, or that it did not reach, as `pending`, never as `failed`.

#### Scenario: The search index is warming

- **WHEN** the search index answers a `finish` search with its warming refusal
- **THEN** the recall check is `pending` and the sample starts no further search
- **AND** the searches the sample did not reach count as `pending`, not as missed or failed

### Requirement: The Cell's Filer Backs Off A Stage That Moves Nothing

The cell's filer SHALL stop calling `file` on a stage once `adoption_run.FILING_STALL_CALLS` `working` replies in a row have repeated the counts and the page position of the reply before them. It SHALL park the stage with the stop `IMPORT_FILING_STALLED` and a reason that names the number of calls and says it will try again, ask for no support, and call again after a delay that doubles from 60 s to a cap of 15 minutes.

#### Scenario: A stage cannot move

- **WHEN** the filer's `file` calls on a stage return `working` with the same counts and page position, for the stall limit
- **THEN** the stage is parked with `IMPORT_FILING_STALLED`, with no need and the reason "filing made no progress in N calls; it will try again"
- **AND** the filer calls again after the delay, and a stall in a row doubles it up to 15 minutes
- **AND** an agent's `file` call lists it again with its full count of calls

### Requirement: The Cell's Filer Stands Aside From A Stage That An Agent Files

The cell's filer SHALL make no `file` call on a stage while an agent's `file` call on it runs or ended less than twice the mutation lock's hold limit ago, and SHALL carry on once no agent has called for that long. A `done` or `stopped` reply, or a `file` call with `wait` false, SHALL end the wait. The filer's own `file` call SHALL NOT list the stage with the filer again.

#### Scenario: An agent files a stage the cell also lists

- **WHEN** an agent's `file` calls on a registered stage keep arriving, each returning `working`
- **THEN** the filer makes no call on the stage
- **AND** once no agent has called for the quiet window, the filer files the stage to its end and each file is filed once

#### Scenario: The agent hands the stage to the cell

- **WHEN** an agent that filed the stage calls `file` with `wait` false inside the quiet window
- **THEN** the filer files the stage at once, not after the window

#### Scenario: The filer's own call

- **WHEN** the filer's `file` call on a stage runs the `file` command
- **THEN** the command does not list the stage with the filer again

### Requirement: The Filing View Says That An Agent Files The Stage

While the filer stands aside from a stage, the stage SHALL stay `working` with no stop and no need, and the filing view SHALL carry a `note` that says an agent files it. Each reply of the agent's call SHALL move the record's counts and `as_of`. The filer SHALL write no record for the wait, and the `note` SHALL end with the wait.

#### Scenario: A client reads the view while an agent files

- **WHEN** a client reads the filing view of a stage that an agent has just filed a page of
- **THEN** `state` is `working`, `stop` is null, `needs` is empty and `note` says an agent files the stage
- **AND** `progress` holds the counts of the agent's last reply, and the record's `as_of` does not change while the filer waits

#### Scenario: The cell files the stage

- **WHEN** the quiet window has ended and the filer has filed the stage
- **THEN** the filing view carries no `note`

### Requirement: A Step That Moves Shows Its Progress In The Page Position

The page position of a `file` reply SHALL change while a step makes progress with no count changing: `sources_read` while the plan or the apply reads the Sources over several calls, `copies_settled` while a `finish` removes staged copies, `copies_to_compare` while finished pages compare the staged copies that they left out, and `set_aside` while a read of an app export leaves items out by the entry's own rule. A field SHALL be present only while its step runs.

#### Scenario: A cold read of the Sources spans more than the stall limit

- **WHEN** a read of the Sources takes more calls than the stall limit under a waiting writer
- **THEN** each reply's page position carries a larger `sources_read`, and the filer counts no stall

#### Scenario: An export read that sets messages aside spans more than the stall limit

- **WHEN** a read of a mailbox leaves out each message that it meets, so it derives no file and changes no count, for more calls than the stall limit
- **THEN** each reply's page position carries a larger `set_aside`, and the filer counts no stall

#### Scenario: A comparison of a finished import spans more than the stall limit

- **WHEN** a comparison of the copies that a finished import left out takes more calls than the stall limit under a waiting writer
- **THEN** each reply's page position carries a smaller `copies_to_compare`, and the filer counts no stall

### Requirement: A Chunk's Size Is Bounded By Its Timed Evidence

A chunk SHALL be at most `APPLY_CHUNK_GROWTH` times the largest chunk the run has timed. While a writer waits for the boundary, the first chunk of a call SHALL be sized to last one turn, or up to twice the commit's fixed part when that is longer, and the call SHALL end after it.

#### Scenario: A pacer has timed only small chunks

- **WHEN** the run's largest timed chunk has 16 items and 253 are pending
- **THEN** the next chunk has at most 32 items

### Requirement: A File Call Reads An App Export As A Step Of Its Own

When a stage holds app exports, a `file` call SHALL read their conversations as a step that ends the call. It SHALL run a scan step (`start`, `rescan`) only as the first step of a call. The first call of a stage SHALL find the exports before its scan and SHALL NOT read their items.

#### Scenario: A call that read an export ends before it scans

- **WHEN** a `file` call has read conversations of an export of the stage
- **THEN** the call returns `filing: working` and no scan has run in it
- **AND** each next call reads more of the export until it has been read to its end, and the call after the last of them runs the scan as its first step

#### Scenario: The reading ends for a waiting write

- **WHEN** an interactive writer waits while a `file` call reads an export
- **THEN** the call ends after a turn of conversations and the writer commits
- **AND** the next call goes on from the conversations already read

### Requirement: A Source Page Refused For Now Ends A Read Of The Earlier Imports

A `plan` or `apply` read of the earlier imports that meets a Source page which the filesystem refuses for now (`CAPABILITY_UNAVAILABLE`, `IDENTITY_CHANGED`) SHALL end as an incomplete read and SHALL NOT take the page as one with no imports. The next call SHALL read the page again.

#### Scenario: A page is refused during a plan

- **WHEN** a `plan` meets a Source page that the held filesystem refuses for now
- **THEN** the read ends incomplete and the plan files no item against a partial index
- **AND** a later call reads the page again and plans from the whole index

### Requirement: A Finished Import Compares Its Left-Out Texts Once More

A finished page SHALL compare each staged copy that it left as `source_differs` once more, unless the outcome records a comparison with the committed Source page. A copy whose text the committed page holds SHALL go and count as filed, also when the store moved the page. Any other copy SHALL stay `source_differs`. The page SHALL stay finished.

#### Scenario: A finished import left out saved texts

- **WHEN** a finished import lists three texts as `source_differs`, and the committed pages hold two of them
- **THEN** the comparison removes the two staged copies, counts both texts as filed and leaves one text as `source_differs`
- **AND** a repeat of the call changes nothing

### Requirement: A Finished Page Reports The Counts As They Are Now

For a page that ended with a text as `source_differs`, a status read and a repeated `finish` SHALL show the residual and the consumed count that the stage and the outcomes give at that time. This SHALL hold for each page of a paged scan and for each caller, also when the comparison was of another page or by another caller.

#### Scenario: The last page counted the copies of the earlier pages

- **WHEN** a comparison settles the left-out texts of each page of a paged scan
- **THEN** the status of the last page lists none of them, and names no review and no discard

#### Scenario: A restricted caller settled the copies

- **WHEN** the `file` call of a restricted caller settles the copies of a page that the owner finished
- **THEN** the owner's status of that page counts them as filed

### Requirement: The Comparison Starts Without A Person

On start, the filer SHALL compare for each `done` filing record that lists `source_differs`, records no comparison and has a stage folder. A `file` call on the folder SHALL compare before it answers `done` again. A status read SHALL NOT compare. The record SHALL stay `done`, with its report, until the comparison ends, unless the stage holds new files to file. A call that cannot compare SHALL add no stop and no need to the record.

#### Scenario: A server starts with a finished import that owes a comparison

- **WHEN** a cell starts with such a record, and the login that registered the import is valid
- **THEN** the filing view lists only the texts that their pages do not hold
- **AND** the next start makes no call for that import

#### Scenario: A login has ended

- **WHEN** the login that registered such an import has ended, before the comparison or between two of its calls
- **THEN** the filing view stays `done` and names no need

### Requirement: A Stopped Comparison Loses Nothing

A comparison SHALL go on over as many calls as the hold needs. A copy that is already gone SHALL be settled through the Source page that holds its text. A store that cannot be read SHALL fail the call and remove no copy. A restricted caller SHALL compare only the copies that it sees, and the others SHALL stay owed.

#### Scenario: A comparison stops before it is recorded

- **WHEN** a call stops after it removed a staged copy and before it saved the page
- **THEN** the next `file` call counts that text as filed
