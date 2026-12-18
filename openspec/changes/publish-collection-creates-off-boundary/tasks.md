## 1. Review the change before implementation

- [x] 1.1 Give the proposal, design and spec delta, with the code paths that they cite, to a blind critic. Fix each finding that would change a reader's decision, or answer it on evidence.
      Verified: the critic returned SOUND after the recovery and mixed-load disk budget corrections.

## 2. Publish a routine create outside the vault boundary

Write each step's test first where the step changes logic that branches.

- [x] 2.1 Replace the coalesced publisher's 30 s copy deadline with `PUBLISH_CEILING_SECONDS`, and comment its basis. Pass the cancellation check into the private verification copy. Do not grow the limit after a failure.
      Verify: `test_a_large_store_publishes_past_the_request_deadline` and T3 pass.
- [x] 2.2 Register the publisher copy's snapshot with `connection.pinned_read` under one fixed holder label. Skip the truncating checkpoint while that pin is open, whatever its age. Keep passive checkpoints.
      Verify: T7 passes.
- [x] 2.3 Classify a create as routine from its intent, the fence, the expected marker, the absence of a supersede and the admitted store instance. Keep the tenure admitted for a routine create in `create_new` and `_resume_locked`. Keep today's bootstrap path for every other create.
      Verify: `test_a_non_routine_create_keeps_the_bootstrap_state` and T1 pass.
- [x] 2.4 Give the create request's attempt the rest of the mutation timeout since the request took the boundary, and skip it when none remains. Then answer `pending` and mark the coalesced publisher due now. Say in the `pending` answer that the caller need not resend.
      Verify: `test_a_create_on_a_small_store_finishes_in_its_request`, `test_a_late_attempt_is_skipped` and T1 pass.
- [x] 2.5 In `create_new`, before `_replay_create`, find a pending create intent with the request's id by indexed reads. For such a replay, read coverage and cut over or answer `pending`, with no publication attempt and no chain walk.
      Verify: T5 passes.
- [x] 2.6 Read the coverage facts in `_create_tick` without the boundary: the published head, epoch and intent digest, the pending publication's phase and the create's sequence. Cut over only when all of them match. Log a failed cutover and check again after the retry interval.
      Verify: `test_a_replica_that_does_not_cover_the_create_leaves_the_marker` passes.
- [x] 2.7 Make the routine cutover recheck those facts, the fence, the marker preimage and file ownership, and hash the installed name. Defer on any mismatch: never call `settle_installed`, stop a copy or record divergence. Remove each genesis chain walk and the view publication from the cutover.
      Verify: T1 passes with a copy in flight at the cutover and no divergence recorded.
- [x] 2.8 Refuse a request for the pending collection with `COLLECTION_STORE_BUSY`, `COLLECTION_STORE_PUBLICATION_HELD` or the failed cutover's code, each with its own text. Refuse a second create before it writes with the same code and text.
      Verify: T1, `test_a_second_create_waits_for_the_first` and the updated test of 3.5 pass.
- [x] 2.9 Make `ownership._canonical` with a `check` remove a pending create's participants, as the path without a `check` does.
      Verify: T1's title lookup of an existing collection answers.
- [x] 2.10 Let `_routed_store` pass a served routine create whose intent is `pending` or `marker_admitted`. Refuse after `takeover.decide` when the action is not `admit`.
      Verify: T2 and T6 pass.
- [x] 2.11 Record in `PublicationResult` whether an attempt stopped at its time limit or was cancelled. Set it from the publisher's deadline and cancellation checks, a cancelled snapshot, a held copy's `OSError` with `errno.ETIMEDOUT`, and the private copy's cancellation check. In `_settle`, admit a same-instance re-admission (action `admit`) on that result only, as a held one is. Confirm the lease first, keep the import-original refusal, and mark the publisher due.
      Verify: T2 and T4 pass.
- [x] 2.12 Let an adopter or a restore accept a replica that carries a routine create's intent when the marker is the intent's expected marker. Make `_restamp` keep that intent; keep clearing it at the target marker. Make the admission publication record the published head, epoch and intent digest again.
      Verify: T6 passes.
- [x] 2.13 Carry the stopgap's empty-stage retirement and its refusal before a create writes, if they have not merged.
      Verify: T3 and the stopgap's own tests pass.
- [x] 2.14 Let the writer's create take an optional first row. Append it in the create's own SQLite transaction, through the append's checks, as a second chained transaction in that commit. Record it under the call's own identity, with the request hash that the plain append computes for the same call once the title resolves. Keep the create's own request hash.
      Verify: T8 passes, including the resend after the cutover.
- [x] 2.15 Make `_append_creating` pass the row to a store collection's create and answer one outcome for both. On `pending`, append nothing, say that both are committed and carry the row's item key and version. Answer `unavailable` and every error after the commit as `pending` or committed for both. Keep create then append for a Markdown collection, with `unapplied` naming a row that its append did not save. Carry that answer from the stopgap if it has not merged.
      Verify: T8 passes.
- [x] 2.16 Before `_append_creating` drafts, find the call's create under `<request id>:create` by indexed reads. Compare the row's request hash and natural key, then replay the first outcome or refuse with `IDEMPOTENCY_KEY_REUSED`. Before the refusal of 2.8, replay as `pending` a request for the pending collection whose identity and request hash name a committed transaction.
      Verify: T8's resends pass on a vault without vocabulary v2.

## 3. Prove the change

- [x] 3.1 T1: in a service test, hold the outside copy's fill. Commit an append to an existing collection and a page save, and answer a title lookup in an existing collection. Refuse a request for the new collection, and find no view file of it. Release the fill. Commit another write and hold the next copy, so that it is in flight at the cutover. The marker then names the new collection, no divergence is recorded, and a spy on the marker replacement sees the create's transaction in the installed replica.
      Verify: `test_a_routine_create_holds_only_its_own_collection` passes.
- [x] 3.2 T2: restart the service while a routine create is pending and its copy is slow. The re-admission's copy reaches its time limit, and the tenure is admitted. A write to another collection commits before the copy finishes, and the store thread then finishes the create.
      Verify: `test_a_restart_with_a_pending_create_readmits_and_finishes` passes.
- [x] 3.3 T3: stop the outside copy part way through its fill several times: once by an orderly waiter, once by a service stop and once during the private verification copy. No workspace entry that holds publication remains.
      Verify: `test_repeated_stopped_copies_leave_no_kept_workspace` passes.
- [x] 3.4 T4: an adoption whose copy does not finish, and a same-instance re-admission whose copy fails with an injected file system error, each refuse with `COLLECTION_STORE_FLUSH_PENDING`.
      Verify: `test_a_copy_failure_other_than_time_still_waits` passes.
- [x] 3.5 Change `test_a_served_create_that_misses_its_publication_deadline_recovers_without_an_owner_step` to the new contract. The append targets an existing collection and commits while the create is pending, and a request for the new collection refuses with `COLLECTION_STORE_BUSY`. The stop hands off, because its flush publishes a replica that carries the create, and the next service finishes the create. A changed marker refuses the new collection with `COLLECTION_STORE_MARKER_CONFLICT` while other writes commit.
      Verify: the test passes.
- [x] 3.6 T5: resend a pending create while its copy is held. The replay answers `pending` without a publication attempt or a chain walk, and an append to another collection commits meanwhile. A resend after a covering publication cuts over.
      Verify: `test_a_resent_create_does_not_hold_the_vault` passes.
- [x] 3.7 T6: adopt a replica that carries a routine create's intent with the marker at the intent's expected marker. The intent survives the restamp. After admission, the marker names the new collection and the intent is cleared. With an unrelated marker the adoption refuses with `COLLECTION_STORE_SYNC_PENDING`.
      Verify: `test_an_adopter_finishes_a_routine_create` passes before and after replica publication. An interrupted marker flush keeps the intent until a durable retry.
- [x] 3.8 T7: while the publisher's copy holds its registered pin and the write-ahead log passes its limit, new reads take snapshots without a refusal, and no truncating checkpoint runs.
      Verify: `test_a_long_copy_does_not_close_the_reader_gate` passes.
- [x] 3.9 Add a user note.
      Verify: the `User note decision` check passes.
- [x] 3.10 T8: on a vault without vocabulary v2, on the direct route and the queued intake route, make `add_record` with `new_collection` answer `pending` on a store collection. The row commits with the create, and the answer reports both committed with the row's item key and version. Restart the service before the cutover, and in a second case adopt the store; the finished collection holds the row once. A resend while pending answers `pending`, a resend after the cutover replays the row through the plain append, and neither adds a second row. A resend with a different row refuses with `IDEMPOTENCY_KEY_REUSED`. A row that fails a check inside the create's transaction leaves no collection. Inject a failure after the commit, once in the create's recovery check and once in a later preparation check: the call answers `pending` or committed for both, and the store thread finishes the collection with the row once. On the Markdown route, an append that fails after the create answers committed with `unapplied` naming the row, and the queued save fails as incomplete with its input kept.
      Verify: `test_a_pending_create_keeps_its_first_row` and `test_a_failure_after_the_create_commit_answers_for_its_row` pass.
- [x] 3.11 A create whose head the coordinator has not acknowledged answers committed but uncertain. No request, retry or sweep renews the lease: each checks the head that the renewer last had acknowledged, and only the renewer's thread renews, on the narrow and the wide route. A retry while the head is owed stays uncertain. A retry after a same-host restart settles the save with the row's receipt, and so does every later retry. A retry whose live store no longer holds the create answers an unknown outcome, never saved. The redeem sweep and the queued-save sweep read an owed claim again on later passes, with a cursor that keeps owed rows from starving older ones, and settle it once the head is acknowledged. A record that cannot be written answers unknown. A create never waits under the vault boundary for the renewal that it asks for, and a request that arrives during a renewal starts one follow-up renewal. A create in a process with no renewer thread renews once after the vault boundary ends, so its reply confirms.
      Verify: `test_an_unreported_create_never_renews_on_the_store_thread_and_its_retries_after_a_restart_return_the_row`, `test_a_routine_create_never_waits_under_the_vault_for_the_renewal_it_requests`, `test_a_renewal_request_during_a_renewal_starts_one_follow_up_that_reports_the_newer_head`, `test_rows_whose_claims_stay_open_do_not_starve_older_rows`, `test_a_retry_of_an_unreported_create_that_the_live_store_no_longer_holds_answers_lost`, `test_a_commit_whose_head_is_unreported_reads_as_unknown_until_its_report_lands`, `test_a_queued_save_whose_commit_owes_its_head_report_settles_once_the_head_is_acknowledged`, `test_an_unreported_commit_whose_record_cannot_be_written_answers_unknown`, `test_second_create_without_a_renewer_answers_confirmed` and `test_a_resent_create_does_not_hold_the_vault` pass.
- [x] 3.12 Carry the first row only into a routine create. A call whose create the store admits but that is not routine refuses with `COLLECTION_STORE_BUSY` before anything commits, and the same call creates both once the create is routine.
      Verify: `test_a_create_that_is_not_routine_refuses_its_first_row_before_it_commits` passes.

## 4. Remove the stopgap's growing wait and deadline

- [x] 4.1 After this change ships, remove from the routine create path the stopgap's doubling retry wait and its growing deadline under the vault boundary (`publication_seconds` up to its cap). The request's attempt keeps the deadline of 2.4. Keep a capped back-off only for a non-routine create. Keep the stopgap's empty-stage retirement and its refusal before a create writes.
      Verify: no routine-create path holds the vault boundary longer, or waits longer, after a failure. The tests of section 3 pass.
      Done: the doubling wait and the growing deadline reach only a non-routine resume. A failed cutover waits its fixed retry interval, also under requests. `test_a_routine_create_whose_cutover_fails_retries_at_its_fixed_interval_even_under_requests` passes.

## 5. Measure on a production-sized store

- [ ] 5.1 Before release, run a routine create with the candidate on a disposable store of production size under host load. Repeat with the released package. Compare all bounds from the Records load target before and after the write change, on the same generated fixtures. Measure the request's whole hold and the cutover's hold under the vault boundary, each split into its parts. Measure the head report's time after the request leaves the boundary, and check that the vault boundary has no holder during it. Measure the copy time, snapshot lifetime, log growth rate, read latency and stop hold. Run the documented vault save load and its derived writes alongside Records writes during the copy. Record simultaneous vaults, combined log growth, stage space and the available space above the deployment reserve per volume. Check the observed peak and the sum at the copy ceiling against that budget. Keep the numbers in private evidence.
      Verify: both disk estimates fit before release, other writes commit during the copy, and the copy finishes well within the ceiling. The record states whether each hold stayed below the mutation timeout. The public record states only these outcomes.
      Still needed: a run in which a copy publishes, with the cutover's hold split into its parts (fence read, replica hash, manifest discovery, projection scan).
- [ ] 5.2 Change the ceiling if the copy did not finish well within it. If a hold did not stay below the mutation timeout, open the follow-up that the design's Risks section names.
      Verify: the ceiling's value and basis are in the code comment, and any follow-up exists.
      Follow-up: the replica's boundary steps, the swap included, now run between two store-thread turns. Each step holds the store thread, closes the gate to new store checkouts, drains the borrowers and mutations in flight within half of one mutation timeout, then takes the boundary. A refused swap step, the first or one after a hash outside the boundary, keeps the finished copy and tries again. Tests: `test_the_replica_publishes_while_the_store_thread_is_never_idle`, `test_a_refused_swap_keeps_its_copy_and_publishes_it_once_the_store_drains` (`tests/test_collection_store_service.py`).

## 6. Record the deferred work

- [x] 6.1 Open a follow-up for the release, stop and export flushes: copy outside the boundary first, then hold the boundary only to swap when the head has not moved. Attach the stop flush's measurement from 5.1 as private evidence.
      Verify: the follow-up exists and names this change.
      Opened as #4093. The stop flush's measurement from the first 5.1 run is in private evidence.
- [x] 6.2 Open a follow-up to route the served import's finish through the coverage check and cutover of this change. Include its own crash analysis for the late held files.
      Verify: the follow-up exists and names this change.
      Opened as #4094.
