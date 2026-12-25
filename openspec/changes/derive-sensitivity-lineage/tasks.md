# Tasks

## 1. Contract

- [x] 1.1 Write this change, move `make-vault-store-canonical` tasks 11.1 and 11.2 here, and replace its sensitivity-generation requirement and stale-route wording.

## 2. Selector and relations

- [x] 2.1 Pin the stored claim forms, each with a canary that fails before lineage: path, title and `memory:` forms of `sources`, a body relation, a store-held relationship, a reverse-bound field, a page that cites a row, a title-form link value, a move, a trash and a recovery in one derivation batch.
- [x] 2.2 Add `inherits_sensitivity` to the relation behaviours and assign it in the core pack.
- [x] 2.3 Add the `sensitivity` selector and its compile rules.

## 3. Stored lineage

- [x] 3.1 Create the owner object, the retired and debt tables, the triggers, the trusted views, the store-guard entries and the rollback registration.
- [x] 3.2 Build the claims function, names, the page step, the row tick, growth, recheck, retired names and retired claims, stamps, the claim-rules digest and the readiness mark.
- [x] 3.3 Call the page step from the derivation and the row tick from the store thread.
  - A restricted Records write proves the rows that it writes in its own transaction when they fit the bulk write limit, then repeats the release check.
  - While only rows that wait for their lineage proof stop the write, the write refuses with the retry outcome.
  - A write whose own changes owe more proofs than the limit refuses with `RESTRICTED_WRITE_TOO_LARGE`, and a write that rows with unknown classes stop refuses with `ROW_SOURCES_UNKNOWN`. Neither is retryable.

## 4. Reads

- [x] 4.1 Add the lineage reader, its prefetch calls and the kernel extension, with the placement tests and explicit empty tuples.
- [x] 4.2 Extend the facts batch, the stored scope sets and the stale route.
- [x] 4.3 Add the request overlay, the unsettled state and the read-door refusal. The overlay reads all pending pages in a fixed number of statements.
- [x] 4.4 Add the stamps to the cache keys.
- [x] 4.5 Wire Records rows, the history companion on both history routes, and binaries.
- [x] 4.6 The owner's rename link repair under a class scope: renaming a page that a class withholds writes its new name into no page that a restricted reader reads (moved from `make-vault-store-canonical` 11.2).

## 5. Writes and owner state

- [x] 5.1 Refuse a non-owner removal of a class label, or a non-owner change of the claim rules, under a class policy. A delegate's claim-rule change applies under the owner's exact approval of its bytes, which it spends; the refusal says that a grant does not cover it and an exact approval does.
  Note: store-mode batches have no v2 support yet. When they gain it, each must consume `exact_required` as the file-mode batch does, so that the save spends the exact approval.
- [x] 5.2 Report lineage state in `memory_settings`, `store-mode status`, `doctor` and `explain`, and correct the classification disclosure. `memory_settings` names the pages and items that each pending removal waits for.
- [x] 5.3 List each removed item that left a name holding the unknown marker in `memory_settings`, with its label value and names, and let the owner page through removals, assess a name by ID and restore uncertainty in a separate change.

## 6. Proof and delivery

- [ ] 6.1 Add lineage layouts to the registered-read canary and equality runs, the lineage equality sequence, one canary per deciding route and the review cases.
- [ ] 6.2 Add the class layouts to the hosted store-load drill and dispatch it once. Accept when every class cell that has a bar meets it, including the canonical p99 hold bar for restricted class-hub row publications and the filtering-read p99 with 256 pages pending derivation. Measure how long filtering reads refuse after an owner change owes every row of a collection above 2,048 rows, and how long one lineage tick that resolves pending removals holds the store thread, a group of removals that claim each other included. Measure the longest transaction of the naming pass and how long filtering reads refuse because of the pass, with two layouts: one labelled page that many pages cite by a trailing path, and one page with many citers that itself cites a labelled page by a trailing path. The second one spreads to all its citers in one transaction. Measure the page debt that the pass leaves in two more layouts: many pages in the trash, long ones and short ones, and many Markdown files that the store does not own.
  - Decided (2026-12-22): the restricted caller's Records query keeps its 300 ms bar at 5,000 rows and has no bar at 100,000. There the drill reports its time, or its `QUERY_TIMEOUT` refusal, as `unbudgeted`. That caller's reply snapshot is a digest of every value it may read, so the query reads the whole collection. A cheaper snapshot changes the continuation contract and belongs to the Records read path's own redesign. The cell does not hold back store mode by default: a class policy compiles only in store mode, so no vault loses a working query by the switch. The owner's query on the same collection must answer at both sizes.
- [ ] 6.3 Add a user note and the scaffold text. Review, merge, release and archive.
  - The scaffold text for `references/page-types.md` (inherited classes and the owner-only class removal) and `_Governance/README.md` (the sensitivity selector) lands here, after the code, so the code's pull request regenerates no plugin file.
