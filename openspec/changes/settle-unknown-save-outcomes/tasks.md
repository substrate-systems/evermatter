## 1. Run an identical call once the outcome is recorded

- [ ] 1.1 In `_stored_answer`, treat an unresolved row as no claim, unless a later save marked it or its earlier claim still runs. Keep unresolved origins in the drainer's cache, and leave the projection and its triggers unchanged. Proof: in `tests/test_write_intake.py`, a queued observation ends `MUTATION_OUTCOME_UNKNOWN`. The same call 10 seconds later commits once and closes the row. Red on `origin/main`, which answers the failed receipt.
- [ ] 1.2 Record the call's claim key on the unknown row that the seam writes. When an identical call meets an unknown terminal, read the intake for a row that names the claim by `claim_key` or `replay_key`. Answer by that row, as design decision 2 says. Make a dismissal end the claim that its row names. Proof: in `tests/test_writer_lease.py` and `tests/test_save_answer_receipt.py`:
  - an interactive covered save that ended unknown commits once on the same call;
  - an open receipt whose replay used the call's key does the same;
  - a save whose row could not be written stays fail-closed;
  - a save settled as `landed` answers "Saved";
  - a dismissed save runs as a new save;
  - a mutation outside custody stays fail-closed.

  The first, second and fifth are red on `origin/main`.
- [ ] 1.3 Make the fail-closed unknown answer lead with the read (`writer_lease.py:3399-3406`). Keep the text at `cli_ops.py:156-160` for a claim that no row records, and drop it from the seam's unknown reply. Proof: the tests of 1.2 check that no reply to a call whose row records the outcome says that every identical retry fails.

## 2. Stop the resend after a later save

- [ ] 2.1 Key a queued unresolved row by its target when it ends, as `record_failure_target` keys a definite failure. Mark unresolved rows, queued and kept, in the settlement's existing target seeks. Count a marked unresolved row once, as not confirmed. Answer an identical call of a marked row with "Not sent again", and run nothing. Proof: in `tests/test_write_intake.py`, a queued save sets a record's status to done and ends unknown. A later save of the same login sets it to blocked. The identical done call then runs nothing, the status stays blocked, and the done save's line holds no resend. Red on `origin/main`, whose line asks for the resend.

## 3. Answer another sign-in by the earlier save's state

- [ ] 3.1 Replace both uses of `_held_by_earlier_save` with one answer by state, built from receipt metadata. Let the newest retained row of the origin decide first. Give the stored outcome of an applied save only to a caller in the row's client registration that passes `_stored_details_admitted`, through the egress filter and without the reference. Give no answer that runs nothing a `retry_after_ms` or a retryable status. Proof: in `tests/test_write_intake.py`, two sign-ins of one client share a token subject. One test for each earlier state checks the commit count, and checks that no reply holds the earlier reference. The states are queued, applying, applied, refused with `INTAKE_LOGIN_REVOKED`, unresolved, and unresolved and marked. One more test shows a restricted sign-in the applied state without the outcome. All but the queued case are red on `origin/main`.
- [ ] 3.2 Before the intake answers "queued" to another sign-in, check the earlier login with `login_state`. When the login has ended and the commit was never reached, end the row with the replay's refusal under a conditional write. Record its call digest in the same transaction, then run the call. Proof: in `tests/test_write_intake.py`, the earlier login ends while its save is queued. A later sign-in's identical call then applies once, and the refused save leaves the notice. Red on `origin/main`.
- [ ] 3.3 Add `completed_claim(origin)` to `IdempotencyStore`. It returns the original identity's completed result within its retry window. Before `_queue_again` queues a give-up, answer from an applied row of the origin within its window, then from `completed_claim`. Proof: in `tests/test_write_intake.py`, a later sign-in's identical save lands interactively after an earlier sign-in's give-up. The earlier sign-in then sends it again, and one commit results. Red on `origin/main`, where the later sign-in is held.

## 4. Settle by evidence

- [ ] 4.1 When a queued replay ends with an unresolved effect, run `write_intake_target.check` under the row's principal, within a bounded read budget. End a match applied and marked inferred. Proof: in `tests/test_write_intake.py`, a queued Records update's replay ends unknown while the row holds the sent values. The save ends applied, and no notice names it. Red on `origin/main`.
- [ ] 4.2 On a matching resend, read the earlier claim of an unknown row that has a `replay_key`. Read the same claims in one sweep step of at most 64 rows. Settle a definite claim as the replay would. Create the partial index with the first such row. Proof: in `tests/test_write_intake_sweep.py`, an open receipt's claim completes in a second process after its row ended unknown. One sweep pass ends the row applied, and a resend before that pass gets the applied answer. A claim that stays unknown leaves the row and runs nothing.
- [ ] 4.3 Add a sweep step for queued unresolved rows that an earlier release left with their arguments and no digest. Take at most 64 rows a pass. Give each row its call digest and its target key, and one target check under its principal within a read budget. Proof: in `tests/test_write_intake_sweep.py`, a store seeded as an earlier release leaves it holds an unknown Records edit whose values match and an unknown observation. One pass ends the edit applied and inferred. The observation's identical call then closes it.

## 5. Close and word

- [ ] 5.1 Record the call digest of a queued unresolved save in `record_failed_call`. Let a committed save close unresolved rows of the same call: queued rows through `_failed_by_call`, and kept rows through the kept lookup. Use the reach of a definite failure. When a closed row's effect is `append` or `create`, add one agent sentence about a possible second copy. Proof: in `tests/test_write_intake_notice.py`, an observation sent again lands. Its not-confirmed line leaves the notice, and the reply carries the sentence once. An identical Records edit closes its row with no sentence.
- [ ] 5.2 Complete `decide_review_item` with `settle` and `landed` on an unresolved row in the same call, on a personal install and on a Cloud cell. Give it the reach of a dismissal, a failed queued row included. Keep `not_landed` and `dismiss` as prepared decisions. Update the `outcome` field's description and regenerate the tool surface contract. Proof: in `tests/test_write_intake_settle.py`, a queued and a kept unknown save each end applied and inferred, with no link, no vault write and no notice line. The same holds with the Cloud switch off. A refused kept save is refused. Red on `origin/main`.
- [ ] 5.3 Keep the next step in one constant in `write_intake_settle.py`. Use it in the seam's reply, the notice line for queued and kept saves, the `unsettled_writes` entry (`write_intake.py:4336-4338`) and the agent refusal's Cloud branch. Remove `cloud_unknown_help`. Proof: the tests of 1.1, 2.1 and 3.1 and `tests/test_caller_visible_refusals.py` check two things. No reply that runs nothing carries a retry. No first sentence or named line holds a command or an error code.
- [ ] 5.4 Prove three behaviours on a real model, with realistic and hostile inputs:
  - a not-confirmed reply makes the agent read the target, then settle the save as landed or send the same call unchanged;
  - a marked line makes the agent tell the person and send nothing;
  - a reply that runs nothing makes the agent read rather than retry.

  Obtain spend authority before any metered run. Evidence: the transcripts and the release version.

## 6. Delivery

- [ ] 6.1 Add a user note under `user-notes/`.
- [ ] 6.2 Run the OpenSpec strict gate on this change before and after each edit. Proof: the gate passes.
- [ ] 6.3 In task 6.6 of `keep-every-write-attempt`, replace the outcome-unknown sentence with a pointer to this change.
- [ ] 6.4 Use the released wheel and disposable state seeded as an earlier release leaves it. Make one save end unknown, and send it again from the same sign-in and from a later one. Settle another save as landed, and let the sweep bring the seeded rows up to date. Evidence: the replies, the not-confirmed counts before and after, and the release version.
- [ ] 6.5 Archive after `scope-queued-write-receipts`, `unify-durable-write-receipts`, `name-every-failed-save` and `keep-every-write-attempt`.
