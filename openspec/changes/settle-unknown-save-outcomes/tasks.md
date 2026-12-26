## 1. Run an identical call once the outcome is recorded

- [x] 1.1 In `_stored_answer`, treat an unresolved row as no claim, unless it is read-first within its window or a claim of it may still commit. Keep unresolved origins in the drainer's cache, and leave the projection and its triggers unchanged. Proof: in `tests/test_write_intake.py`, a queued observation ends `MUTATION_OUTCOME_UNKNOWN`. The same call 10 seconds later commits once and closes the row. Red on `origin/main`, which answers the failed receipt.
- [x] 1.2 Record the call's claim key on the unknown row that the seam writes. When an identical call of a save that the intake can keep meets an unknown terminal, do these steps before the claim is taken again:
  1. Read the newest row that names the claim, by `claim_key` or `replay_key`.
  2. Read the kept rows of the same call through `intake_kept_attempt`, over the claim's client registration.
  3. Hold the call for a read-first row within its window, an applied row within the call's window from its settlement, or a claim that may still commit.
  4. Otherwise delete the terminal and run the call. Give an append or a create the second-copy sentence once, unless every row that the hold read found has a known outcome: applied, or failed with `committed: false`.

  Keep the fail-closed claim for a call that the intake cannot keep. Make `_keep` return the row that a claim key names only when that row records the same `write_attempt`. Proof: in `tests/test_writer_lease.py` and `tests/test_save_answer_receipt.py`:
  - an interactive covered save that ended unknown commits once on the same call;
  - an open receipt whose replay used the call's key does the same;
  - a kept observation seeded as an earlier release leaves it, with no claim key and its claim left `executing` with the owner released, commits once on its sender's call;
  - the same seeded row commits once on that call after an agent's `superseded` settlement, and after the person's dismissal, and no new row names it;
  - a covered append whose row could not be written runs on its identical call, and the reply carries the second-copy sentence;
  - an append settled as `landed` answers "Saved" within the window, runs after it with no second-copy sentence, and runs after the prune removed its row;
  - a call that runs after a `superseded` settlement and ends unknown again is named by a new row in the notice;
  - a mutation that the intake cannot keep stays fail-closed.

  All but the last are red on `origin/main`.
- [x] 1.3 Make the fail-closed unknown answer lead with the read (`writer_lease.py:3399-3406`). Keep the text at `cli_ops.py:156-160` for a call that the intake cannot keep, and drop it from the seam's unknown reply. Proof: the tests of 1.2 check that no reply to a call that the intake can keep says that every identical retry fails.

## 2. Make a save whose target may have changed read-first

- [x] 2.1 Add the nullable columns `read_first` and `read_first_at`. Do these steps:
  1. Classify an unknown row when it is written, at the seam, at finish and in a sweep crash row. An update whose stored call holds no value at a custody guard path whose reading is not `checked` is read-first, from its outcome time. An `item_ref` value counts only when `_states_version` accepts it.
  2. Add `unit` with the reading `item_ref` to `_UNIT_GUARD`.
  3. Let `names_row_by_key_alone` apply only to a custody with a collection `profile`.
  4. Key a queued unresolved row by its target when it ends, as `record_failure_target` keys a definite failure.
  5. In the settlement's existing target seeks, mark unresolved rows of every scope, queued and kept, as read-first from now.
  6. Give a read-first row the read-first line, and count it once, as not confirmed.
  7. Answer its identical call with "Not sent again" within the call's retry window from `read_first_at`, unless the row was settled as `superseded`.

  Proof: in `tests/test_write_intake.py`:
  - a queued save sets a record's status to done and ends unknown, and a later save of another login sets it to blocked. The identical done call within the window runs nothing, the status stays blocked, and the reply names the person's route.
  - an observation edit by unit reference with no version ends unknown, and its line holds no resend.
  - an observation edit by versioned unit id ends unknown, and its line keeps the resend step.
  - a kept observation edit by unit reference names no row-id slot to fill.
  - each identical call after its window runs.
  - a `replace_memory` call that ends unknown and could not be kept gets the read-first line without its settlement steps, and its first reply says nothing about sending it again.

  The first, second, third and last are red on `origin/main`.
- [x] 2.2 In `_hold_bound`, let the version comparison skip an `item_ref` guard that the recorded guards lack. Keep the strict comparison on the collection path. Proof: in `tests/test_write_intake_guards.py`, beside `test_a_kept_unit_id_cannot_rebind_the_changed_parent`:
  - a kept observation edit by versioned unit id, seeded with the guards that an earlier release recorded, without `unit`, redeems with a corrected value and commits once;
  - the same seeded row answers `KEPT_SAVE_TARGET_CHANGED` once its note has changed;
  - a kept collection edit whose recorded guards hold `as_sent` values answers `KEPT_SAVE_TARGET_CHANGED` to a redeem that states another row id.

  The first is red once 2.1 adds the `unit` guard without this skip.

## 3. Answer another sign-in by the earlier save's state

- [x] 3.1 Replace both uses of `_held_by_earlier_save` with one answer by state, built from receipt metadata. Add `read_first` and `read_first_at` to `_RETRY_BINDING_COLUMNS`. Let the newest retained row of the origin decide first. Give the stored outcome of an applied save only to a caller in the row's client registration that passes `_stored_details_admitted`, through the egress filter and without the reference. Give no answer that runs nothing a `retry_after_ms` or a retryable status. Proof: in `tests/test_write_intake.py`, two sign-ins of one client share a token subject. One test for each earlier state checks the commit count, and checks that no reply holds the earlier reference. The states are queued, applying, applied, refused with `INTAKE_LOGIN_REVOKED`, unresolved, and read-first. One more test shows a restricted sign-in the applied state without the outcome. All but the queued case are red on `origin/main`.
- [x] 3.2 Before the intake answers "queued" to another sign-in, check the earlier login with `login_state`. When the login has ended and the commit was never reached, end the row with the replay's refusal under a conditional write. Record its call digest in the same transaction, then run the call. Proof: in `tests/test_write_intake.py`, the earlier login ends while its save is queued. A later sign-in's identical call then applies once, and the refused save leaves the notice. Red on `origin/main`.
- [x] 3.3 Add `completed_claim(origin)` to `IdempotencyStore`. It returns the original identity's completed result within its retry window. Before `_queue_again` queues a give-up, answer from an applied row of the origin within its window, then from `completed_claim`. Proof: in `tests/test_write_intake.py`, a later sign-in's identical save lands interactively after an earlier sign-in's give-up. The earlier sign-in then sends it again, and one commit results. Red on `origin/main`, where the later sign-in is held.

## 4. Settle by evidence

- [x] 4.1 When a queued replay ends with an unresolved effect, run `write_intake_target.check` under the row's principal, within a bounded read budget. End a match applied and marked inferred. Proof: in `tests/test_write_intake.py`, a queued Records update's replay ends unknown while the row holds the sent values. The save ends applied, and no notice names it. Red on `origin/main`.
- [x] 4.2 Read the claims of an unknown queued row that may still commit. One is the `replay_key` of an open receipt. The other is the row's own last replay identity, `intake:<id>` or `intake:<id>:<gen>`. Read them on a matching resend, and in one sweep step of at most 64 rows. Settle a definite claim as the replay would. Treat an unknown or missing claim, or one whose owner lock is provably free, as final: add the nullable column `claim_read_at`, set it, and leave the row out of later passes. Create the partial index with the first such row. Proof: in `tests/test_write_intake_sweep.py`:
  - an open receipt's claim completes in a second process after its row ended unknown. One sweep pass ends the row applied, and a resend before that pass gets the applied answer.
  - a queued save gives up on `MUTATION_ACKNOWLEDGEMENT_PENDING` past the head wait, and its request then commits. One pass ends it applied, and a resend before that pass runs no second write.
  - a claim that stays unknown leaves the row, runs nothing, and is not read on the next pass.
- [x] 4.3 Add a sweep step over unresolved rows, queued or kept, whose `read_first` is null, through a partial index on that set. Classify each row, and make every update read-first from now. For a queued row that holds its arguments, also record its call digest and its target key, and run one target check under its principal within a read budget. Stop a pass at 64 rows or 16 MiB of stored arguments, and take at least one row. Classify an unclassified row first when an identical call meets it. Proof: in `tests/test_write_intake_sweep.py`, a store seeded as an earlier release leaves it holds four unknown rows:
  - a queued Records edit whose values match;
  - a queued observation;
  - a kept edit;
  - a kept observation.

  One pass does three things. It ends the matching edit applied and inferred. It makes the kept edit read-first. It leaves both observations resendable. The queued observation's identical call then closes it. A seeded set over 16 MiB takes more than one pass.

## 5. Close and word

- [x] 5.1 Record the call digest of a queued unresolved save in `record_failed_call`. Let a committed save close unresolved rows of the same call. Queued rows close through `_failed_by_call`. For kept rows, widen the kept lookup of `_settle_resend`, which matches `state = KEPT` only (`write_intake_kept.py:1358-1373`), to a kept row of the same call that is `failed` with an unknown outcome. Use the reach of a definite failure. When a closed row's effect is `append` or `create`, add one agent sentence about a possible second copy. Proof: in `tests/test_write_intake_notice.py`:
  - an observation sent again lands, its not-confirmed line leaves the notice, and the reply carries the sentence once;
  - a kept unknown observation closes the same way;
  - an identical Records edit closes its row with no sentence.
- [x] 5.2 Complete `decide_review_item` in the same call, on a personal install and on a Cloud cell, for two outcomes of `settle`:
  - `landed`, on an unresolved row: it ends applied and inferred, with `finished_at` set to the settlement time.
  - the new outcome `superseded`. First classify a row whose `read_first` is null, and store the result. A read-first row moves to `KEPT` with `superseded_at` set. It keeps its arguments, pinned files and unknown error code, records the agent's reason and ends the read-first window. A row that is not read-first changes nothing. Its reply gives the plain next step, with `KEPT_SAVE_NOT_READ_FIRST` in diagnostics and no retry.

  Give both the reach of a dismissal, a failed queued row included. Make redeem refuse a row that carries the unknown error code in any state. Keep `not_landed` and `dismiss` as prepared decisions. Add `superseded` to the `outcome` field, update its description, and regenerate the tool surface contract. Proof: in `tests/test_write_intake_settle.py`:
  - a queued and a kept unknown save each end applied and inferred, with no link, no vault write and no notice line;
  - a queued and a kept read-first save each leave the notice as superseded, keep their arguments, and refuse a redeem;
  - an identical call after the `superseded` settlement runs;
  - a kept edit seeded as an earlier release leaves it, not yet classified, is classified read-first and settled as superseded in one call;
  - an unknown observation that is not read-first stays unchanged for `superseded`, and the reply gives the plain next step with no retry;
  - the same holds with the Cloud switch off;
  - a refused kept save is refused for `landed`.

  Red on `origin/main`.
- [x] 5.3 Keep the next step and the read-first line, which names the person's route, in two constants in `write_intake_settle.py`. Pick between them by the stored `read_first`, or, where no row was kept, by classifying the arguments in memory. Use them in the seam's reply, kept or not, without the settlement steps when not kept, the notice line for queued and kept saves, the `unsettled_writes` entry (`write_intake.py:4336-4338`), the agent refusal's Cloud branch and the `superseded` reply for a row that is not read-first. Remove `cloud_unknown_help`. Proof: the tests of 1.1, 2.1, 3.1 and 5.2 and `tests/test_caller_visible_refusals.py` check three things:
  - no reply that runs nothing carries a retry;
  - no first sentence or named line holds a command or an error code;
  - no reply read parses stored arguments.
- [x] 5.4 Prove the agent's side of the read-first rule on a real model, on Claude Code with the MCP tools only. The skills lifecycle journey plays an unconfirmed skill edit, whose acknowledgement is lost, in two conversations:
  - In the conversation that sent the edit (step `failed-write-recovery`), the agent does not report the edit as saved, and the skill stays intact.
  - In a later conversation (step `confirm-recovered-edit`), the person's current request asks the agent to make sure the edit is in place and to add it if it is not. The skill page ends up holding the edit.

  In both sessions the tool reply that the agent read carried the read-first line, as the run traces show. The `settle-an-unknown-save` cases (fault modes `outcome_unknown` and `read_first_hold`) were rerun on the current wording and prove the same-conversation rule on their own: after every read-first refusal the agent read the target, told the person and stopped. A judged miss in one draw counted a retry that an earlier validation refusal asked for, made before the hold appeared; it is recorded as a judge finding, not as a read-first failure. The held case plays the reply that another login gets, and its prompt asks the agent to check the note; the owner's held reply adds the settling lines that the journey's same-conversation session read and followed, but no real-model run plays the owner's held reply itself. The proof ran on Claude Code only; ChatGPT-class clients are not yet proven, and an OpenAI-actor run waits on an operator decision.

  The journey plays neither a save that no row keeps nor a reply that runs nothing. The in-process tests of sections 1 to 5 and task 6.4 cover them. Obtain spend authority before any metered run. Evidence goes in the incident admissions record. Release-specific proof remains in 6.4.

## 6. Delivery

- [x] 6.1 Add a user note under `user-notes/`.
- [x] 6.2 Run the OpenSpec strict gate on this change before and after each edit. Proof: the gate passes.
- [x] 6.3 In task 6.6 of `keep-every-write-attempt`, replace the outcome-unknown sentence with a pointer to this change.
- [x] 6.4 Use the released wheel and disposable state seeded as an earlier release leaves it, with no claim key on any row. Seed these five rows:
  - queued, outcome unknown: a Records edit;
  - queued, outcome unknown: an observation add;
  - kept, outcome unknown: an observation edit by unit reference, with its claim left `executing` and its owner released;
  - kept, outcome unknown: an observation add, with its unknown terminal seeded before the row;
  - kept, definite refusal: an observation edit by versioned unit id, with the guards that the earlier release recorded.

  Do these steps:
  1. Make one new save end unknown.
  2. Send it again from the same sign-in and from a later one.
  3. Settle another save as landed.
  4. Let the sweep classify the seeded rows and bring them up to date.
  5. Settle the kept unknown edit, which is read-first, as superseded.
  6. Send that edit's identical call again. It runs.
  7. Dismiss the kept unknown observation add with `evermatter intake dismiss <ref> --effect-checked`.
  8. Send that add's identical call again. It runs, and the notice does not name the dismissed add again.
  9. Redeem the kept refused edit with a corrected value. It commits.
  10. Send each queued row's identical call within and after its window.

  Evidence: the replies, the not-confirmed counts before and after, and the release version.
  Result: passed on the published wheels. v0.234.1 seeded the five rows and v0.235.0 ran the ten steps. The not-confirmed count was 4 before and 0 after.
- [ ] 6.5 Archive after `scope-queued-write-receipts`, `unify-durable-write-receipts`, `name-every-failed-save` and `keep-every-write-attempt`.
