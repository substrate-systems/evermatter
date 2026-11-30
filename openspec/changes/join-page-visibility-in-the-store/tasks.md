## 1. Scope-set table, epoch, pass, currency proof and the named-exception count

- [ ] 1.1 Land this change (proposal, design, specs, tasks and the `epistemic-graph` delta) after its blind critic review and a clean strict gate.
  - Done when: the pull request merges with the critic's verdict on it, and the strict gate passes on `main`.
- [ ] 1.2 Add the tables `page_scope_set`, `scope_set` and `scope_set_queue` as a new owner object, with no change to `page_admission` or `FACTS_VERSION`. Write them in `vault_store/derive.py` through the unchanged membership kernel: `evaluate_subject` for a plain page, and `evaluate_snapshot` (`membership.py:909`), which reads the parent, for a part or frame. Write no row under a blocked policy, write rows under a conflicted policy, and store unresolved membership as `unresolved`.
  - Done when: a store-mode commit test shows the stored scope set equals the membership evaluation for the same page at the same snapshot: `evaluate_subject` for a plain page, and `evaluate_snapshot` for a single-level part and a frame. A container child gets no row. Unresolved membership is stored as `unresolved`. A blocked policy writes no row, and a conflicted policy writes rows.
- [ ] 1.3 Compute the epoch from the release version, a scope-set version, `FACTS_VERSION`, `membership.subject_inputs` and a digest of the recall-exclusion inputs (the access file's excluded tier and its fail-closed state). No separate policy fingerprint joins it, because `subject_inputs` already carries it. Run the re-derivation pass on the store thread as a scheduler tick, in bounded batches, outside the warm-up, once for each epoch with a watermark. The pass covers every page with no current resolved row: a queued path, no row, an `unresolved` row or an old epoch. Order it: `scope_set_queue`, then inheriting rows, then plain rows.
  - Done when: tests show a policy-document edit (scopes, rules or grants) and a release upgrade each move the epoch, a session grant, the purpose and audience that a caller presents, and a tombstone move none, an organisation-cap edit moves it as a rule edit does, a recovery of the access file from its fail-closed state moves it, a page derived under a blocked policy, a transient `unresolved` row (retried on a doubling delay that stops at ten minutes, and reset by a queue entry or an epoch move) and a child derived before its parent are each retried by the pass, a page that gets no row by design is visited once for each epoch, a registry pass moves it only when it changes `subject_inputs`, and the warm-up finishes without waiting for the pass. The drill report records the absence window after a release upgrade at the load target, as the time until the pass's watermark covers every page. If the window is too long, the report puts the measurement to the owner as open question 3 and does not change the epoch.
- [ ] 1.4 Add a parent's children to `scope_set_queue` in the parent's derivation transaction, and queue no derivation intent.
  - Done when: a test changes a parent's bytes. Its children are absent for a filtering caller until the pass drains the queue, and the derivation backlog is unchanged. A second test, under a sensitivity policy, raises a parent's class with no byte change: its part is absent until the pass re-derives it.
- [ ] 1.5 Stage the rows in migration, compare them with one fresh derivation in verification, fill older stores in the owner pass, and drop the tables in rollback through `store_mode_objects`.
  - Done when: tests cover migration, verification, the owner pass and rollback, and a git revert of the batch leaves an ignored table with D13's facts still serving.
- [ ] 1.6 Measure the count of distinct scope sets (D1) and the count of named exceptions (D4), counting container children and payload-tree pages as well as collection layers, on the store-load drill vault and on a copy of a real vault.
  - Done when: the drill report names both counts. The scope-set count is far below the page count. If the exception count is large, the remedies of D4 land before any reader converts: a scope set from collection governance metadata for collection layers, and a stored row derived through `evaluate_snapshot`, with the parent-hash check, the queue rules and the release rule (the parent at `LEVEL_FULL` and its sidecar decision full, as a join on the parent's level in the admitted view), for container children. This task records that decision.
- [ ] 1.7 Show that the dark batch changes no read.
  - Done when: the registered-read run under a restricted caller gives the same results on the drill vault before and after the batch, and a drill dispatch shows the declared store-load budgets still met.

## 2. Admitted view, governed page views, authorizer guard and parity checks

- [ ] 2.1 Build the admitted view once for each request on the request scope: whether a filter applies, the blocked state (`policy.blocked`), a level for each scope set, the named exceptions decided by `_decide_path` before the first governed statement, the tombstone list and the sensitivity flag.
  - Done when: a test shows one decision for each distinct scope set and none for each page, a blocked policy, an unresolved principal and an unresolved connector boundary each yield no rows, no field of the view outlives the request, and a conflicted policy that has a last good compile serves rows.
- [ ] 2.2 Bind the admitted view through one helper in `request_snapshot`, `records_page_snapshot` and `pinned`. It binds every connection that `snapshot()` opens for the request, including inherited-context workers, and unbinds it on release. Bind an explicit system view for background builders.
  - Done when: a worker-thread read gets the caller's rows, a connection with no binding gets no rows from a governed view, and a detached Records command reads pages and links through the governed views.
- [ ] 2.3 Create the TEMP views at connection open, before `query_only`: inner views with a per-connection random name, then `named_pages`, `released_pages`, `full_pages` and `notice_pages`. `named_pages` and `notice_pages` expose `path` and `level` only. The other views expose identity and metadata columns only.
  - Done when: a test reads each view as a filtering caller and as an unfiltered caller, and a probe on the bundled SQLite confirms that `query_only` refuses DDL afterwards and that the predicates run once for each statement.
- [ ] 2.4 Implement the stale route for simple pages under a policy with no sensitivity selector.
  - Done when: with a moved epoch, a simple page answers as the per-path chain does. A part, a frame, a page in pending lineage and any page whose proof fails under a sensitivity policy are absent until the pass. A scope set that the request has not seen gets its level. A worker-thread read takes the route without `read.request_memo`.
- [ ] 2.5 Implement the authorizer in record mode: the static rules of D9, including TRANSACTION in the action whitelist, trusted system views for governance and background builders, and a CI check that fails on a protected read outside a governed view. The record-mode protected set includes `store_pages` and `page_admission`.
  - Done when: the bundled SQLite repeats the probe results (PRAGMA writes, DDL and ATTACH refused; a CTE named like a public view refused; recursive walks and counts over governed views allowed), and the record-mode run over every registered read reports no protected read outside a governed view.
- [ ] 2.6 Convert identity resolution, the page listings that read store tables, and the `StoreSnapshot` methods as D9 splits them: `pages` and `index_folder_counts` read governed views, while `children`, `page_paths` and `page_bodies_before` read a trusted view.
  - Done when: for each converted reader, the old and the new route give the same result on the drill vault apart from the named differences and exceptions, and the pull request records both.
- [ ] 2.7 Add the equality check and the canary run. The equality check runs on a small generated vault for each drill caller layout and each registered read that has an argument generator. The canary run enumerates every registered read from the registry.
  - Done when: the canary run reports no leak of a canary path, title or count, and the equality check lists the base-commit differences, each mapped to a named difference or exception or fixed.
- [ ] 2.8 Make the deadline refusal name the retry and the narrowing (D10).
  - Done when: a test shows a deadline cut refuses, tells the caller to retry once and then to narrow with a lower `limit`, `depth` or `max_nodes`, and serves no partial result.
- [ ] 2.9 Add one staleness or fail-closed case for each input in the parity proof of the design that this batch reaches.
  - Done when: cases cover page commit, parent change, policy-document edit, release upgrade, a parent's class rise under a sensitivity policy with no byte change, a filtering writer whose write-path existence check sees a withheld page (a case-variant sibling is refused, as today), session grant, tombstone, blocked policy, conflicted policy, unresolved principal, unresolved membership, unbound worker, a part during a pass, a page in pending lineage, a detached Records command and an inbound title link, each showing a stale row never answers.
- [ ] 2.10 Run the sensitivity change's every-read-door test when it has landed. Otherwise the canary run of 2.7 stands in for it.
  - Done when: the run asserts that no registered read leaks a withheld path, title or count to a filtering caller.

## 3. Link candidates

- [ ] 3.1 Prove the equivalence of D7 first: resolving stored candidates by rank among the released pages equals `_normalize_wikilink` with `visible`.
  - Done when: a test covers the homonym set of task 3.5 of `make-vault-store-canonical` (stem, title, mixed, root-path, fully withheld and Unicode) and every case matches. If one differs, batch 4 keeps homonym-group re-resolution, and this task records why.
- [ ] 3.2 Store `link_candidate(name_key, candidate_path, axis_rank)`, keyed by name key, and resolve for each view through `released_links`. State the placeholder rule: a reader that reads placeholders gets a placeholder, and a reader that drops them gets nothing.
  - Done when: the derivation test shows the rows equal one fresh derivation, a new homonym adds one row, and migration, rollback, the owner pass and a git revert are covered.
- [ ] 3.3 Check whether the rows of the entity-mention change can serve as `link_candidate`, and record the result.
  - Done when: this task names the reuse or the reason for a separate table.

## 4. Graph and inbound readers, production deny, deletions

- [ ] 4.1 Convert every reader of the graph and inbound families: `neighbors_for`, `graph_context`, relation participants, `read_connections`, `relation_census`, `topic_brief`, `unit_embeds`, `unit_moves`, `epistemic_dimensions`, `dreamer_families`, the viewer map, `list_inbound_links` and the move-or-delete inbound check. Build `released_links`, `released_edges`, `released_nodes`, `released_units` and `released_inbound`, with each page-bearing table mapped to a view as D6 lists.
  - Done when: for each reader, the old and the new route give the same result on the drill vault, the parity checks of 2.7 pass, and a hub's visible inbound count is one statement. A title link and a prior-path link do not count as inbound. A stem counts only when it is unique among released pages. The old and new routes agree on the drill vault.
- [ ] 4.2 Apply limits and cuts as D10 says: a row limit counts released rows, and a deadline cut refuses with a retry outcome.
  - Done when: tests show a limit that skips withheld rows, and a deadline cut that refuses and serves no partial result.
- [ ] 4.3 Deny each table family in production once its last reader has converted.
  - Done when: the record-mode run reports no protected read outside a governed view for that family, and a test shows an unconverted read of a denied family errors.
- [ ] 4.4 Delete, after D7: `_kept_many`, the store branches of `target_changes` and `_withheld_name_keys`, the restricted `_derive`, the homonym cache and the visibility loop of `_select_inbound_wikilinks`.
  - Done when: the equality check, the canary run and the registered-read run pass, and the drill shows no scalar decision for ordinary link candidates.
- [ ] 4.5 Narrow the evidence obligations: path evidence and authored-currency obligations stay with `add-graph-traversal-queries`. Point that change's design at `released_nodes` and `released_edges`.
  - Done when: a recursive query over the two views breaks a path at a withheld page in a test, and the traversal change cites the views by name.
- [ ] 4.6 Confirm the declared store-load budgets after this batch.
  - Done when: a drill dispatch at the load target passes every declared cell, with a statement-count check that the number of decisions follows the distinct scope sets.

## 5. Admission for `find`, `ask_memory`, the working set and activation

- [ ] 5.1 Draw the `find` pool from `named_pages`, keep notices in spare slots, keep `_admitted_corpus_statistics` keyed by the admitted relation's content and the generation, and never rank a filtering caller with FTS5 `bm25()`.
  - Done when: a `find` test with many better-ranked withheld pages returns the released hits that the vault without them returns, and no withheld page. A test shows a restricted caller's document-frequency statistics do not include withheld pages.
- [ ] 5.2 Convert `ask_memory`, the working set and activation to the governed views. Protect the lexical page rows and `semantic_units`.
  - Done when: each converted route has a recorded old-and-new comparison on the drill vault, and the parity checks and the registered-read run pass.
- [ ] 5.3 Delete the per-path loop of `_stored_admission_many` for converted readers, and the published verdicts and `_page_signatures` walk of the lexical catalogue for `find` admission. Keep D13's map, `_decide_path` and the admitted statistics.
  - Done when: the deleted routes are gone, the terminal postfilter still decides each path that a result names, and the parity checks pass.
- [ ] 5.4 Confirm the declared store-load budgets after this batch.
  - Done when: a drill dispatch at the load target passes every declared cell.
