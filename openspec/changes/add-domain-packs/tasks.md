# Tasks

## 1. Format and record

- [x] 1.1 Add `src/evermatter/domain_packs/` and read pack format 1 from a folder or a zip: required keys, unknown keys refused, the three part kinds, symbols with literal identities and literal part links refused, `path` confinement, and capabilities as declared text. Reuse the `archive_members.py` member-name, symbolic-link and bounded-extraction checks, and add only the pack bounds. Unit tests cover each refusal and its fix text.
- [x] 1.2 Add the record of installed packs at `_Packs/installed-packs.json`, guarded by content hash, with the per-part fields of the design. Leave the guidance-pack selection file and its writers unchanged.
- [x] 1.3 Compute each part's canonical hash: collection, skill without `status`, and vocabulary entry, with symbols in resolved form and system-written keys left out.
- [x] 1.4 Add a generic reading-list pack under `tests/fixtures/packs/` in two versions, with a `relations` vocabulary part that a `link` field needs. v2 adds one saved view and changes one skill step. Keep it out of the wheel.

## 2. Preview and install

- [x] 2.1 Extract the reference-target rule from `collection_store/reference_declarations.py` into one function that create and preview both call: one natural-key field typed `string`, `date` or `datetime`, on a collection that is not derived.
- [x] 2.2 Resolve symbols and order parts from them: vocabulary, skills, then collections in reference order. Close every reference cycle, a self-reference included, by create without the closing references and then a guarded revise. Write the storage block that the target vault creates.
- [x] 2.3 Implement `pack.preview`. It lists every part with its target and action, each skill's whole text, vocabulary additions and present keys, capabilities, preconditions and collisions. Collisions come from path and live skill name, never from search. Title matches are listed without mapping, and the pack's own landed parts show as already present. It validates collection parts as create does, against one function's view of the vault's registries plus the pack's own `upsert` entries, and returns `plan_id` only for a complete plan.
- [x] 2.4 Report the collection-store precondition with the store admission's own refusal: `COLLECTION_STORE_COORDINATION_REQUIRED` with its Cloud text or its coordinator setup step, or `COLLECTION_STORE_ENROLLMENT_REQUIRED` with the offline enrolment step. Install never enrols a store.
- [x] 2.5 Implement `pack.install`. It refuses a missing or differing `plan_id`. Before any part lands, it keeps the source at its source path (D4) and records the confirmed plan and its `plan_id`. It writes skills with `lifecycle_statuses.pack_status_for_class("retired")`, creates collections, records each part as it lands, and applies the skill switch rule last.
- [x] 2.6 Resume against the recorded plan's `plan_id`. An integration test stops install between two collections and proves that a re-run creates no duplicate. Prove the adoption of a landed part that has no record entry, and a stop at an unexpected target.
- [x] 2.7 Resolve collisions by `map` and `skip` only. For a mapped collection with a blocking difference, hold the part and propose the optional fields that `records.validate` accepts. Never revise a mapped collection at install.
- [x] 2.8 Register the `pack_part_held` review family. Each item shows both versions and a bounded three-way diff, with the base read from the kept source, and names the calls that resolve it. It clears from the record, and a dismissal leaves the part held.
- [x] 2.9 Implement the one skill switch rule: a pack's created skills are on, with their declared status, only when the pack is not disabled and no mapped part is held for a blocking difference that the user has not accepted. Rerun the blocking check first, and write a status only where the page carries the status that a pack operation last wrote.
- [x] 2.10 Resolve a held part as `take_pack` or `keep_mine`, or a held mapped part as `accept_differences`, through a confirmed install at the installed version, then apply the switch rule. `accept_differences` accepts exactly the differences that preview listed and the plan carries, records them, releases the part and says that the skill may fail to write until it or the collection is adapted. A new difference outside the accepted list holds the part again. For a mapped collection, `take_pack` adds only the proposed optional fields, and `keep_mine` with an unfixed blocking difference records the base and leaves the part held.
- [x] 2.11 Apply vocabulary parts through the registry save as `upsert` of absent keys only. Skip identical keys, treat differing keys as collisions, and refuse other verbs.
- [x] 2.12 Accept only a vault zip path on remote surfaces, and also a local folder or zip in the CLI. Refuse a host path from a remote caller, naming the upload flow, and a pack folder inside managed knowledge, each with its fix. Check that the existing upload flow stores a zip's own bytes at a vault path that install can read.

## 3. Disable, enable and capture routing

- [x] 3.1 Implement `pack.disable` and `pack.enable` as a change of the pack's disabled mark followed by the switch rule. Prove that enable after a fixed blocking difference gives the declared status, never the `retired` placeholder. Touch no collection, row, vocabulary entry or mapped skill.
- [x] 3.2 Put the switched-off check once in `capture_method.resolve`, so the write advisory, subject records and inspection get it. Give a reader of the page the switched-off reason, and keep one shared reason for missing and withheld pages.
- [x] 3.3 Measure the write-advisory route before and after 3.2 on production-sized generated data, with the same instrument, and record that the route stays within its budget.
  Recorded: the route function that the `post_commit.records_routing` span wraps, timed in five processes before and after 3.2 on one generated vault (60 collections, 3,000 pages, the routed collection declaring a skill method). The difference lies inside the run-to-run spread, and the route stays far inside the `ordinary-write-warm` bar of the request latency contract (p95 below 1,000 ms for the whole write).
- [x] 3.4 Make an approval refusal for a `SKILL.md` ref name the status route and `pack.disable`, testing the file name only.

## 4. Export

- [x] 4.1 Implement `pack.export`. It reads only the selected parts, strips identities, system-written keys, `storage` and skill `status`, writes symbols for selected parts and writes `pack.yaml`. It never reads rows.
- [x] 4.2 Run the refused and listed checks over every exported text, with ids for listed findings. Run `name_mentions.py` over prose and every string value in frontmatter and manifest YAML, skill descriptions included, for entity types that carry the `self_identity` attribute. Report the owner states `unidentified`, `ambiguous` and `unknown`. State in every result the cases that the check does not cover, shared names and `name_mentions: skip` pages included.
- [x] 4.3 Write the zip at `_Packs/exports/<id>-<version>.zip`, and to a local path from the CLI. Check that the existing file download serves that path, or extend the download to serve it.
  Checked: the self-hosted `/download?path=` route serves the export zip as it serves any vault file. The Cloud-cell download and `transfer_artifact` serve only recorded originals, so they do not serve it (open item for the agent surface, task 6).

## 5. Upgrade (deferrable: may ship in a later batch of this change when no second version of a real pack exists once groups 1 to 4 ship)

- [x] 5.1 Implement the three-way comparison, with the base read from the record and the kept source. Unit tests cover each row of the design's table.
- [x] 5.2 Implement `pack.upgrade`. It refuses a pack not held or a version that is not higher, records the target version and `plan_id`, and keeps the new source first. It edits an untouched skill in place, keeping its identity, created time and status. It applies a collection change only when `records.validate` accepts it, and holds the rest.
- [x] 5.3 Keep a disabled pack disabled through upgrade: new skill parts arrive off, and the closing step returns to `disabled` and applies the switch rule. Resolve held parts through a confirmed upgrade. Prove that upgrade resumes after a stop.

## 6. Surface, setup and docs

- [x] 6.1 Add the pack grouped command: `pack.preview` on `inspect_memory`; `pack.install`, `pack.upgrade`, `pack.disable`, `pack.enable` and `pack.export` on `manage_memory`; the `evermatter pack` CLI; and REST. Make them owner-only, outcome first, with a diagnostics part. Regenerate the MCP schema baseline and the tool-surface fingerprint.
- [x] 6.2 Show guidance packs and installed domain packs in one list in setup, the TUI and bootstrap's pack section, read from the selection file and the record.
- [x] 6.3 Make `docs/knowledge-packs.md` the one pack document: the format, the operations, the store precondition and guidance packs. Remove its deferral sentence.
- [x] 6.4 Document the pack operations generically in the skill scaffold's tool reference and regenerate its derived copies. The scaffold leak test passes.
- [x] 6.5 Add one file under `user-notes/`.

## 7. Proof, handoffs and delivery

- [x] 7.1 Add one end-to-end test over a temporary vault with the reading-list pack: install, user edit, upgrade, disable, enable and export. Run the scoped tests and name the scope.
- [x] 7.2 Run the OpenSpec strict gate and the public-artifact privacy gate.
- [x] 7.3 Get a full blind review of the batch, because install writes stored data and instructions.
- [ ] 7.4 On the released version, on a self-hosted vault with an enrolled store, run P1 to P6 with a real domain pack kept outside the repository and with the reading-list pack. Run P2, P4 and P6 with a fresh agent on a real model, P6 from a plain request with no hint. Record each result. For P4, record whether the agent reached the skill through the catalogue or search. For P3, use `accept_differences` with a skill adapted to the collection, and record the row written through it.
- [x] 7.5 Hand the short-turn catalogue finding, with its hand-run evidence, to the owner of `recognize-situations-and-project-methods`.
- [ ] 7.6 Hand the epistemic-dimensions finding for collection rows to the Records and epistemic-model owners. Include the evidence: the hand-made verdict-stage, evidence and preference fields, and the domain whose single mutable rating cannot express them.
- [ ] 7.7 Hand the queued-refused-write finding to the Records and retry-safe-mutation owners. Include the evidence: the `edit_record` natural-key refusal and the `records.revise` system-view-block refusal, each left queued and later reported as an unknown save.
- [ ] 7.8 When every task above is done, sync the deltas into the canonical specs and archive the change with `openspec archive`.
