# Proposal

## Why

A user who builds a working system in one domain, such as a reading list with its collections, its workflow skill and its capture routing, cannot give that system to a second vault or take a newer version of it. Every part already exists as ordinary vault content. Nothing bundles the parts, applies them in one step, remembers where they came from, or switches them off without deleting data.

A hand run of every pack operation with today's tools (2026-12-09) showed where an agent fails or needs help:

- A collection reference names its target by identity, so an installer must create collections in order and read each new identity back.
- No step applies several parts together. An install that stopped part-way left collections whose capture method named a skill that was never written.
- Nothing records which pack version a vault holds or what a part looked like when it arrived. An upgrade worked only because the old pack version still lay beside the new one on disk.
- Nothing maps a pack part onto a collection the user already keeps. The agent listed most differences and proposed no mapping.
- A search-based check for an existing skill missed a skill written on disk, so the clash surfaced at write time, after other parts had landed.
- Asked to turn a pack off, an agent tried procedure revocation, which refuses a skill page, and stopped. With a hint it set a status, but every collection's capture method still named the switched-off skill and inspection stayed silent.
- A hand export had to strip identities, replace references and find the owner's name in prose. Nothing checked for private values or links that leave the pack.
- A pack folder kept inside a vault exposes its workflow skill before install, because every `SKILL.md` outside Sources and Evidence is a live skill.

The records spec defers "machine-readable collection blueprints and activation". This change specifies that activation.

One limit stays outside this change. Real packs declare references between their collections, and references need the collection store. Cloud cells do not provide a store yet. A fresh self-hosted vault gets one only when the owner enrols it offline, with the service stopped. Until that changes, a pack with references installs only on a self-hosted vault whose owner enrolled the store.

## What Changes

- A **pack** is a declared bundle of ordinary Evermatter parts: collection manifests without rows, workflow skills, add-only vocabulary entries and declared optional capabilities. Saved views and capture-method links travel inside the manifests. Symbols (`@<part id>`) stand for identities that the target vault assigns at install.
- Install copies each part into the vault, where it becomes ordinary user-owned content. A record of installed packs, `_Packs/installed-packs.json`, keeps per-part provenance: pack id, version, the part's target and the hash of the part as installed. Install keeps each applied source as a zip under `_Packs/sources/`, so a later review can show a part's base text.
- One operation family, one call each: `pack.preview` on `inspect_memory`, and `pack.install`, `pack.upgrade`, `pack.disable`, `pack.enable` and `pack.export` on `manage_memory`. The CLI and REST reach the same leaf.
- Preview lists the pack parts, additions, capabilities, collisions, and preconditions. Install applies only the confirmed plan and can resume it after a stop. A new skill becomes available only after the pack's parts settle.
- A collision resolves only by an explicit mapping onto an existing collection or skill, or by skipping the part. A title match is listed and never mapped. The owner confirms one set of optional fields before Records checks the revision against the rows. When it differs in a way that the pack's skill cannot write, the skills stay off until the user resolves it.
- Upgrade compares each part three ways: the hash as installed, the user's current part and the new version. An untouched part updates. A part the user changed becomes a review item. A collection change applies only when the guarded revise's own dry run accepts it. The switch rule pauses managed skills during a collection change. A disabled pack stays disabled.
- Disable switches the pack's skills off by status and never deletes data. Capture routing, subject records and inspection stop treating a switched-off skill as a capture method. Enable restores managed skills when no collection blocks them. One rule decides every skill's status, and no pack operation overwrites a status that the user set by hand.
- Export builds a pack from selected vault parts. It refuses identities, references and links that leave the pack, the owner's names and paths that start with the managed root, the vault's host root or a drive letter. It lists URLs, saved-view literals and the names of the vault's people and organisations for the user to accept, and states what its check does not read.
- The six shipped knowledge packs become guidance packs within the same concept. Their selection file keeps its schema, and setup, the TUI and bootstrap show one list read from both files.
- A procedure-approval refusal for a skill page names how to switch a skill off.

Nothing runs until a caller asks. Packs ship nowhere in the product release, and domain content never enters `src/`. Install reads a zip kept in the vault, or, from the CLI, a local folder or zip. A remote client stores the zip in the vault through the existing upload flow first.

## Capabilities

### New Capabilities

- `domain-packs`: the pack format, the record of installed packs, the kept sources, the six operations and the held-part review family.

### Modified Capabilities

- `records`: the deferral of collection blueprints and activation is replaced by packs.
- `cognition-layer`: knowledge packs become guidance packs within the one pack concept.
- `guided-setup`: setup lists guidance packs and installed packs together.
- `agent-bootstrap-contract`: bootstrap's pack section lists guidance packs and gives the owner a bounded summary of installed domain packs.
- `structured-collections`: a switched-off skill is no capture method.
- `procedure-approval`: an approval refusal for a skill page names the status switch and `pack.disable`.

## Out of scope, with owners

- **A collection store on Cloud cells, and online enrolment.** The brief's outcome depends on them for every pack with references. Store-mode vault creation and first-start migration on a self-hosted vault belong to `move-structured-collections-to-sqlite` and ship behind capabilities that are not yet released. Migrating Cloud cells is a later step of that change. Writer-lease coordination on a Cloud cell, which the store needs there, has no change yet. Preview states the precondition honestly until these exist.
- **Rows outside the epistemic dimensions.** Collection rows do not take part in the shipped dimensions such as currency and uncertainty, so each domain re-declares verdict-stage and evidence fields by hand. This goes to the Records and epistemic-model owners as future work. This change does not design it.
- **References to collections outside the pack.** A pack cannot yet bind to a collection that the user keeps for another purpose. The mapping record is shaped so that a later pack format can add such bindings.
- **The skills catalogue on a short trigger turn.** In the hand run, a recall for a short trigger turn returned no skills block and no task methods, while longer turns got both. The cause is not diagnosed. It belongs to the owner of `recognize-situations-and-project-methods` (`skill-loading`, `context-activation`).
- **Refused writes that stay queued.** `edit_record` refuses a natural key, and `records.revise` refuses a manifest that leaves out its system view block. Each refused write stays queued and later sessions report it as an unknown save. These belong to the Records and retry-safe-mutation owners.
- A pack catalogue, signed or shared packs, public first-party packs, and uninstall.

## Impact

- Code: a new `src/evermatter/domain_packs/` package. It reuses `archive_members.py` for zip safety, the reference-target check extracted from `collection_store/reference_declarations.py`, `lifecycle_statuses.pack_status_for_class` for the retired status, and `name_mentions.py` for export's name check.
- Code: `capture_method.resolve` skips a switched-off skill, which reaches `semantic_writes.py`, `subject_records.py` and `record_governance.py`. `procedure_approval_operation.py` names the skill fix.
- Code: the command registry, the public surface operation enum, the setup wizard, the TUI pack list and bootstrap's pack section.
- Docs: `docs/knowledge-packs.md` becomes the one pack document. The skill scaffold's tool reference documents the operations generically.
- Tests: a generic reading-list pack under `tests/fixtures/`, never shipped.
- Data: `_Packs/installed-packs.json` and `_Packs/sources/` are new. The selection file is unchanged. No upgrade barrier.
