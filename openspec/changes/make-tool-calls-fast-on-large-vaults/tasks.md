## 1. Sweep (first release)

- [x] 1.1 The sweep skips opening unchanged files only if the walk reliably matches the held version. Otherwise the sweep can check a binary's version through its handle. It still checks known hashes and held deletes. Ownership reads the layout once per pass. A daily full-hash pass yields to requests (D4).
      Verify: `test_a_sweep_rereads_files_when_the_walk_cannot_witness_change_time` covers an unreliable walk.
      Verify: `test_a_sweep_opens_no_file_whose_walk_shows_the_version_it_hashed_before`, `test_a_sweep_that_trusts_a_files_version_still_settles_a_lost_page_and_a_held_delete`, `test_a_sweep_hashes_again_a_file_written_within_the_settling_window_of_its_hash` and `test_a_full_hash_pass_opens_every_file_whatever_its_version_shows` pass.
- [x] 1.2 A busy boundary in the sweep's media step leaves its offloads for the next run, and the pass completes its follow-up (D5).
      Verify: `test_a_busy_boundary_in_the_sweeps_media_recovery_lets_the_pass_finish_its_follow_up` passes.

## 2. Read spans

- [x] 2.1 Set the `activation-observed` threshold, and add per-span CPU budgets for the hot read spans to `request_latency_contract.json` (D1).
      Verify: `test_each_hot_read_span_has_a_cpu_budget_that_its_read_bar_can_judge` passes.
- [ ] 2.2 Profile lexical scoring, the semantic masks and session-start context on the released build. Record each span's own CPU.
- [ ] 2.3 Bring lexical scoring within budget with array scoring over integer ids and statistics that survive writes (D1).
      Verify: `test_kept_postings_rank_exactly_as_the_full_ranking` and `test_an_unadmitted_edit_keeps_the_warm_ranking` pass. Compare the same synthetic admitted corpus before and after for exact ranking and per-span thread CPU.
- [ ] 2.4 Bring the hybrid find (`recall.semantic.search`) within budget: build the semantic masks with array operations, keep the memo across an append-only catch-up, and move its keyword lanes onto the scoring of 2.3 (D1).
- [ ] 2.5 Bring session-start context within budget (D1).
- [ ] 2.6 The latency watch scores each hot span's per-call CPU against its budget, and the REST door records each call's CPU, so that every door is judged (D1).
- [ ] 2.7 Profile and budget the other hot activation spans: skills, the vocabulary delta, carry, projection, resolve and dataset values. Make their caches survive writes that do not touch their inputs (D1).

## 3. Store thread and shared locks

- [x] 3.1 The store thread's commit hooks wait for the resolver lock only up to a short bound, and the corpus advance gets its own span (D2).
      Verify: `test_a_save_does_not_wait_for_a_reader_that_holds_the_resolver_lock` and `test_a_save_beside_a_readers_short_hold_moves_the_resolver_instead_of_leaving_a_rebuild` pass.
- [x] 3.2 In store mode, the background job folds the catalogue from `pages_changed_since` and refreshes membership even on an empty page delta. It logs the trigger for each whole-vault fold (D3).
      Verify: `test_a_request_with_an_older_snapshot_leaves_the_fold_to_the_background` and `test_a_relationship_only_commit_refreshes_membership_without_a_page_edit` pass.
      Verify: `test_a_deleted_and_a_moved_page_leave_the_catalogue_without_a_whole_vault_fold` and `test_a_policy_change_folds_the_whole_vault_and_logs_that_the_policy_changed` pass.

- [x] 3.3 The store thread's corpus advance takes no corpus lock: it replaces the entry that it derived from, and derives again when another thread replaced that entry first (D2).
      Verify: `test_a_save_does_not_wait_for_a_thread_that_updates_the_corpus`, `test_a_save_whose_corpus_another_thread_replaces_still_moves_it`, `test_a_reader_pinned_before_a_save_leaves_the_newer_corpus`, `test_a_reader_gets_each_outside_file_that_its_walk_saw`, `test_a_whole_build_outlives_a_save_during_its_last_census` and `test_the_first_corpus_holds_what_committed_while_it_was_built` pass.
- [x] 3.4 Distinguish work outside yield points, waits that reach their limit, and passes that resume because a request waits for bulk work. Check matrix catch-up and warm-ups while requests run, and fix the causes found. Give media eviction a yield hook (Context, cost 4).
      Media eviction yields between candidates. The sweep's settle step yields between the chunks that it judges, the chunks that it applies and its media-store checks (`test_settling_evicted_originals_gives_way_to_a_request` covers the checks).
      Work outside yield points, now fixed: the first store-mode sweep after a start, and the due-state rebuild. Nothing waits for either. Verify: `test_a_sweep_reads_no_file_while_a_request_runs` and `test_a_background_rebuild_of_the_projection_gives_way_to_a_request` pass.
      Repeated work, now reduced: each media-recovery pass walked past every original to find its place. When a pass stops at its limit, the next one goes on with its walk; a vault with no more media files than one pass takes still walks afresh each time. Verify: `test_bounded_passes_share_one_walk_and_reach_every_file` passes.
      Passes that meet the same request now divide one progress floor, so together they wait as one pass would. Verify: `test_passes_beside_one_long_request_share_one_progress_floor` passes.
      Left as they are: the semantic step of a store-mode warm-up runs as a request, because writes are refused until it ends. Matrix catch-up refreshes the rows that recall serves, so a delay would make recall staler.
- [x] 3.5 Reuse the resident corpus's current maps for the writer's shared resolver after a store commit (D2).
      Verify: `test_the_writers_shared_resolver_after_a_commit_reads_no_page_of_the_vault` passes.

## 4. Measure and decide

- [ ] 4.1 After each release, measure on the owner's service: each read tool's latency percentiles, the share of a read's wall time off its own CPU, each save's store-queue wait, each thread's CPU and lock-holding time, and readers' waits on the resolver warm-up. Keep the numbers in private evidence.
- [ ] 4.2 Build D6 from 4.1. If a read's own CPU stays under half its wall time after sections 1 to 3, attribute the lock time per thread, and move each Python-bound job that it names and that can compute without the store to a separate process. Otherwise close D6 with the measurement.
