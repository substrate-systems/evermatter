# Review items: the list and the decision

Python is in `src/evermatter/`, the engine in `native/read-engine/src/`. All is *read* unless *measured*.

The engine can decide alone for the unrestricted owner, when the id binds without a queue and its item can be checked without the vault. It refuses all else by name; Python answers.

## 1. One decision, traced

`public_tools._decide_review_item` sends `accept` to `connect_memory` (outside this plan), a list of saves to `dismiss_saves`, the rest to `commands.op_triage_memory`, with `item_id` alone, never a reference beside a fingerprint. `commands._bind_triage_arguments` binds, without a queue:
- the exact id of a stored due entry: `review_ids.bind_decision` takes it from `due_state.stored_by_head`, so the projection suffices
- a held pack's reference with `#` and its version
- a saved-page advisory's reference
- a kept save's reference

For other ids, and a restricted caller's due id, `review_ids.bind` reads whole queues until one holds it. Other bare references bind nowhere: they need a caller that passes `ref`.

"State" is `.review-state.json`. Rows marked * need a pass over all pages; so does a due entry that its page does not settle.

Reference (function) | Reads; writes other than one state record
---|---
due entry (`attention._item_from_projection`) | projection, one page
fused page item* (`attention.item_by_ref`) | held pass or audit; one record per component
activation item* (`attention.item_by_ref`) | `activation.scan`
relation suggestion (`relation_queue.triage`) | graph, one page's candidates (without its page, a bounded queue)
import (`adoption_proposals.triage`) | all runs' proposals, bound files
promotion, working-set advisory (`promotions.triage`, `working_set_learning.triage`) | state
upkeep (`upkeep.triage`) | `dreamer.sqlite`, own pages; also dreamer memory
saved-page advisory (`corpus_aware.triage_write_advisory`) | state, with `surfaced`
held pack (`held.lookup`) | pack record
kept save (`write_intake_settle.prepare`) | intake store; only there
family (`commands._set_family_disposition`) | state; `dispositions`
envelope (`envelope.set_disposition`) | machine config; only there
vocabulary (`vocabulary_review.decide`) | state, evidence pages; `vocabulary`

`attention._resolve_item_by_ref` tries a held pack before the stored entry.

A saved-page advisory's fingerprint is `review_state.last_surfaced_fingerprint`, the newest stamp in `surfaced`; without one the answer is `ITEM_NOT_FOUND`.

On a fused page item, `competing` calls `contradiction_stance.record_stance`: one `apply` per contradiction pair, after reading both pages. A `reopen` that finds its item also calls `contradiction_stance.clear_stance`, likewise. A `reopen` whose reference is on no item goes to `contradiction_stance.clear_orphan_stance`: from the state alone, it clears the stance under that pair reference.

## 2. Finding one item again

`due_state._page_rechecks` covers the first four rows. Each has its own `review_partition`, so never fuses. All checks also read registries.

Category | Smallest input
---|---
`prediction_window`, `question_aging`, `note_cohesion` | the page
`ownership_review` | the page, the asked ledger
`supersession_integrity`, dangling | the page, all page names
`unreflected_observations`, without its grouped backfill | the page, all collection claims, the matched rows
`relation_debt`, `unfinished_experiments` | the page
`entity_type_unregistered`, unknown type | the page; the shown proposal needs the vault
`entity_type_unregistered`, folder | every page of the folder
`unprocessed_source` | the page, the pages in `ingested_into`, page names, corrections
`source_identity_conflict` | the page, its receipt
`stale_review` | the page, its inbound count, the usage log
`corpus_contradictions`, authored | the edge, both pages
`corpus_contradictions`, measured | **vault**: all vectors, then a cap ordered by the usage log too
`supersession_integrity`, several heads | the connected chain, corrections
`original_fixity`, `pack_part_held`, `collection_view_corrections`, `collection_import_gaps` | their own rows or records
`relationship_orphan` | its rows; a file outside the store
`outside_name_advice` | its row, the page, the suggested folder
`bridge_review` | the policy, the bridge page, its dependencies
`unreflected_outcomes` | both bound collections
`recurring_outcomes` | the bound collection, the pages its rows link
`artifact_role_promotion`, `transient_state_review` | **vault**: `artifact_role_state.build`
`entity_recurrence`, `collection_candidate`, `name_drift`, `relationship_role_unmapped` | **vault**: groups over all pages

`attention._rank` fuses the unpartitioned findings of one page. The fingerprint needs every such category's `signal_version`, or else its `detail`, and its related pages; not rank or score. One missing category falsifies it. `component_fingerprints` needs the same reasons one by one. `triage_components` adds categories outside the default list, from a wider pass.

## 3. The state beside the store

Files are in `state_paths.vault_state_dir` unless marked. Each JSON file is replaced whole.

File | Writer and lock | A killed writer leaves
---|---|---
`.review-state.json` | `ReviewStateStore`, cross-process `locked`, `held_fs.publish_bytes` | old or new file; between two `apply` calls, a fused record without its components
`.due-state.json`, `.due-state-candidates.json` | `due_state.save`, candidates first; no cross-process lock | old file, stray temporary file, or a mixed pair
`.due-state-emission.json` | `_write_emission_file`, `_LEDGER_LOCK` in process | old counts
`.due-state-covered.json` | `due_state_queue._write_covered` | an old point; `_start_check` then rebuilds
`.ownership-asked.jsonl` | `ownership_rotation.mark_asked`, process lock, appends | perhaps a cut last line
`.ownership-rotation.json`, `name-drift-refusals.json` | `ownership_rotation`, `name_drift` | old file
`.deferred-index.sqlite` | `vocabulary_review_index.publish_delta` | stale signature: vocabulary says warming
`dreamer.sqlite`, `.write-intake.sqlite`, `.artifact-role-state.sqlite` | their modules | rolled back
`_Adoption/runs/` (in the vault) | `AdoptionRunStore`, run file and journal | older or newer run

With the store write worker, `due_state_queue.payload` serves a projection from memory, newer than its file by up to `SAVE_INTERVAL_SECONDS`. `review_pass.view` holds audit and activation results only in memory. An engine reading the file can miss an entry Python just served: it refuses, never answers "not found". An entry already gone fails the page check.

## 4. Two writers

Rust can take the same lock. `ReviewStateStore.locked` uses `VaultMutationCoordinator` with the key `review-state:<path>`: on POSIX, `flock` on a file in `mutation-locks` named by a hash. `save/boundary.rs` already takes such a lock. Rust must read, change and replace the file inside it. `record_surfaced` takes it without waiting, so cannot overwrite a decision.

Python's publish also enters `reserved_paths._identity_coordination_scope`. Rust must take that `review-state` domain lock too.

These caches compare the file's identity, so a rename to a new file is enough: `review_state._SHARED`, `due_state._CONTENT_TOKENS` (through `_review_content_token`), `dreamer_families.review_state_token`.

`vocabulary_review_index` does not follow: after a foreign write it reports warming until rebuilt. Rust must publish its signature, or Python afterwards.

Store tables would make a decision and its receipt one commit, and end the whole-file rewrite. They cost a schema version, a migration and a way back for older releases: the owner decides. No piece needs them.

## 5. The list

`commands.op_review_memory` dispatches; `review_ids.marks_items` adds ids.

Queue (source) | Engine today
---|---
`due` (`DEFAULT_ATTENTION_CATEGORIES`) | parts
`activation` (`activation.scan`) | parser only
`stale` (`_check_stale_review`) | `inbound_links` rows to count, not the usage log
`contradiction` (`_check_corpus_contradictions`) | authored edges, not the sweep
`unprocessed_sources` (`_check_unprocessed_sources`) | page rows, not coverage
`unlinked` (`_check_relation_debt`) | nearly all
`relation_suggestions` (`relation_queue.build_queue`) | graph rows, not candidates
`imports`, `upkeep`, `vocabulary` (`adoption_proposals.build_queue`, `upkeep.review`, `vocabulary_review.review`) | nothing
`plan_progress` (`plan_progress.review`) | flat queries, no saved views
`procedure_approvals` (`procedure_approval_operation.listing`) | whether an entry exists

The first six can also return `coverage`, `state_summary`, `as_of`, `refreshing` and `quiet_offers`. They also write: `_stamp_first_surfaced` to `surfaced`, `arm_quiet_offer` perhaps a disposition. `vocabulary` writes too.

`procedure_approvals` is cheapest whole: no page pass, review state or stamp. It needs the ledger folder, its key, those pages. `unlinked` is cheapest with items to decide. `derive/graph.rs` drops unresolved links, so a missing `graph_edges` row does not prove debt: the engine must parse the candidates' bodies.

## 6. The order

No case of `decide_review_item` or `list_review_items` exists in `benchmarks/write_conformance/cases.py` (*measured*). `save_protocol.COMMANDS` already names the decision.

All pieces touch `review/`; B and C also `save/`; E, G and I also `derive/`; F `read.rs`; J all. C, D, E, H and I also need a new write case; F, G and J a read case.

Piece (size, needs) | Trap | Proof
---|---|---
A. `apply` as bytes (small) | Python's JSON, dates, retention | `native/test_review_state_parity.py`
B. Locked replacement of the state (middle, A) | domain lock, vocabulary signature | make a two-writer test beside `tests/test_review_state.py`
C. Decide a saved-page advisory (small, B) | `record_surfaced` drops a stamp when the lock is busy, so no fingerprint is found; a found one is not checked against the page | `tests/test_write_advisory_suppression.py`
D. Family disposition (small, B) | registered families come from Python; a chat sends it through `memory_settings` | `tests/test_review_dispositions.py`
E. Bind and decide a due entry, `prediction_window` first (middle, B) | newer projection in memory; shared heads; a reference with two fingerprints is dropped | make a binding test against `stored_by_head` and `bind_decision`; `tests/test_triage_binding.py`
F. List `procedure_approvals` (middle) | the key; unreadable entries | `tests/test_approve_procedure_operation.py`
G. List `unlinked` (middle, B) | unresolved links, stamps | `tests/test_attention.py`
H. Promotions, imports, relations (middle, B) | no id binds without a queue; bound files, candidates | their tests
I. Decide a fused item (large, E, G; J for an id) | one missing category changes the fingerprint; `reopen` clears stances | `tests/test_attention.py`
J. List `due` (large, I) | the measured sweep | –

A and B only prepare; each later piece is useful alone. Each names its refusals: `short_id` (only for ids that need a queue), `restricted_caller`, `other_reference`, `category_not_ported`, `entry_not_stored`, `state_unreadable`, `vocabulary_changed`.

Kept saves, envelope, vocabulary and upkeep wait for their own stores.

## 7. What I could not decide

1. **File or tables for the state?** Keep the file through E. Decide before I, which gains most.
2. **Who refreshes the vocabulary signature?** Python, when it receives the save.
3. **May a Rust list skip its stamps?** No: `surfaced_family`, `effect_counts` and a later binding read them. Refuse when a stamp is due and B is absent.
