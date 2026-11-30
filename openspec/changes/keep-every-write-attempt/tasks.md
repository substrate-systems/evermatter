## Prerequisite

1. Archive `unify-durable-write-receipts` before this change. Its versions of six requirements are the base of this change's MODIFIED blocks: "The intake stays off the uncontended path", "Queued saves land once, in arrival order", "An acknowledgement-pending covered save names its receipt", "Unsettled saves stay on every reply until their state settles", "The unsettled block names how to clear a failed save" and "Callers can read a queued save's outcome".
2. Land the pending-batch outcome work first. It adds the `unapplied` result key with `SAVE_INCOMPLETE`, the retryable `COLLECTION_STORE_BASIS_MOVED` and the scenario "A link value that names no page yet comes first" to the `unify-durable-write-receipts` delta. This change carries those scenarios unchanged and does not specify them again.

## 1. Operation entries and storage

- [ ] 1.1 Add `custody`, the effect kind (`create`, `append`, `update`) and the `target` field tuple to operation entries as data, and derive the covered set and the target check from them. Report `_BUSY_INTAKE_COMMANDS` as an existing hand-kept name list that `custody` can replace.
- [ ] 1.2 Add the intake columns: the `kept` and `redeeming` states, argument form, argument digest, attempt count, target key, claim key, redeem key, owner attempt and phase, superseded mark, told mark, per-file state and pinned file bytes. Add the indexes on (scope, command, argument digest), (scope, state, target key) and the claim key. Add the claim's argument and receipt vault root columns. Verify that a legacy store upgrades in place and that an older reader ignores the new states.

## 2. Kept rows at every exit

- [ ] 2.1 Make the seam `_busy_write_intake` write every synchronous outcome through one upsert keyed on scope, command and argument digest. Carry the grouped command on the typed wire refusal so `RenderedRefusalMiddleware` hands it to the seam after authorization. Write no row for an absorbed busy retry, a queued busy save, an authority refusal, an intake replay or a Records refusal that wrote a held candidate.
- [ ] 2.2 Keep busy saves that the intake cannot queue and the busy Records declared-value refusal, with no held candidate. Change the agent text `RESEND_WITH_A_DECLARED_VALUE` (`collection_refs.py:203-206`) from "Nothing was saved and nothing is held" to the kept reference and the redeem call.
- [ ] 2.3 Store a keyed save's arguments and receipt vault root on its claim, and clear them at the terminal update.
- [ ] 2.4 Mark the store request abandoned under the store condition when a caller without a receipt leaves with `MUTATION_ACKNOWLEDGEMENT_PENDING`, after it checks `done`. Write the `kept` row at the claim delete site only for an abandoned request.
- [ ] 2.5 Run a completion hook after the store request sets `done` (`collection_store/runtime.py:2302` and `:2575`). It writes the `kept` row through the same upsert for an abandonment that raced the claim site and for covered unkeyed saves.
- [ ] 2.6 Settle `MUTATION_OUTCOME_UNKNOWN` by the target check where it is safe, else as a `failed` row marked outcome unknown, with its arguments.
- [ ] 2.7 Lead each reply with its sentence: "Not saved:", "Partly saved:", "Not saved yet.", "Not confirmed yet:" and "Not confirmed:", and the not-kept forms. Put codes in diagnostics.

## 3. Commit-or-fail wait

- [ ] 3.1 Register a waiter for a row under the drainer's condition before the row's insert commits. Make `note_finished` resolve each waiter of the row through its event loop's thread-safe call. Remove a waiter that times out.
- [ ] 3.2 After the 2 s inline absorb, queue the save, return a pending marker from the tool body to free the worker, and await settlement in the async layer up to 8 s from entry.
- [ ] 3.3 Cap waits at 2 per client login and 64 per process, as configuration. Past a cap, queue the save and answer "Not saved yet" at once.
- [ ] 3.4 Mark a row refused inside the wait as told. Make a resend that matches an open save wait on that save's row.
- [ ] 3.5 In the serving process, turn `MUTATION_ACKNOWLEDGEMENT_PENDING` and `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` into an open receipt with receipt-first ordering: write the receipt, mark the request abandoned, then check `done` under the store condition. Let the late outcome settle the receipt.
- [ ] 3.6 Keep stdio and the CLI on the synchronous busy refusal, with content kept, no wait and no notice. Give every covered save the wait in early receipts mode.

## 4. Snapshot checks and edit identity

- [ ] 4.1 Before queueing a Records or store-owned Planning save, check unknown fields, required fields and the named row's binding against the `read_served` snapshot (`collection_store/runtime.py:1152`). Refuse only when a snapshot is served and no open save could change the answer. Never refuse a row that a queued add will create.
- [ ] 4.2 Resolve `edit_record.record` and `edit_plan_item.plan_item` as a versioned id, then a record id or `plan_id`, then a single-field natural key value. Take the stale-ok path of `bound_row` (`collection_refs.py:123`) instead of `ITEM_ID_IS_KEY`, and the same in `_bound_item` (`plan_memory.py:251`). Refuse natural-key twins with both ids.
- [ ] 4.3 Bind once more when the row moves between the bind and the commit, and apply the sent fields over the newer row.
- [ ] 4.4 Add `record_id` and `id` to the `add_record` and `edit_record` replies, and `plan_id` and `id` to the plan item replies. Update the two field descriptions.

## 5. Dead-owner sweep

- [ ] 5.1 Move the body of `exact_commit_evidence` into one `LeaseManager` method, and call it from the invocation and from the sweep.
- [ ] 5.2 Run the sweep at start and on a 30 s timer in the serving process, and once at start in a writer process when no serving process runs. Skip intake-namespace claims and claims that an open receipt or a `redeeming` row names. For each claim, write the row, apply `_abandon_if_dead`'s transition, then clear the claim's arguments and links.
- [ ] 5.3 Implement the target check per effect kind, with the sweep window. An inferred `applied` keeps the arguments; only verified commit evidence clears them.
- [ ] 5.4 Record the redeem phase on `redeeming` rows and resolve dead redeems by phase and claim.

## 6. Redeem, settlement and dismissal

- [ ] 6.1 Add redeem as an operation of the review write command, rendered as `manage_memory` operation `review.redeem_save`. Merge overrides in the row's argument form, validate with the tool's own model, and run once as a keyed save with queueing off. Return a busy redeem to `kept`.
- [ ] 6.2 Make a typed refusal name every failing field, with what to change in each.
- [ ] 6.3 Add the `settle` decision and the `outcome` field to `decide_review_item`, and accept `dismiss` for intake rows. Record the prepared decision and issue the single-use confirmation link.
- [ ] 6.4 Serve the confirmation page on the personal service behind a fresh owner browser sign-in and a form post bound to it. Escape every agent-written and stored value. Refuse MCP tokens and REST keys on the route.
- [ ] 6.5 Add `evermatter intake settle <ref>` with `--landed` and `--not-landed` on local installs.
- [ ] 6.6 Accept a Cloud decision only with the gateway confirmation assertion, behind a switch that stays off until the gateway sets it. Make Cloud replies name review in Cloud Home and no local command. The gateway assertion has no owner yet; record it as an open dependency.
- [ ] 6.7 Trim other listed tool text by at least the bytes that redeem, `settle`, `outcome` and the identity descriptions add. Regenerate the tool surface contract and the derived artifacts, and run the contract check.

## 7. Supersede, files, bounds, notice and coercion

- [ ] 7.1 Compute target keys from results and from kept arguments. Supersede through one point lookup on the (scope, state, target key) index. A short-lived process stats the intake store first.
- [ ] 7.2 Pin staged files of a failed covered save in their own private store, name them by `pinned:<id>` in the stored arguments, and resolve them on redeem under the row's scope check. Release them on redeem or dismissal, and record the kept state in the upload status record.
- [ ] 7.3 Record each file's state for a busy capture that answers `committed: null`. Redeem only the unstored files and lead with "Partly saved".
- [ ] 7.4 Drop a signed link from `kept` and `failed` rows at the grace end only when its bytes were never staged.
- [ ] 7.5 Add `EXOMEM_KEPT_WRITE_MAX_ROWS` and `EXOMEM_KEPT_WRITE_MAX_BYTES`, the 200 ms kept-write bound, the counters for "input not kept" and `kept: unavailable`, and the alert on misses. Say "too large to keep" for arguments over 4 MiB.
- [ ] 7.6 Keep per-scope failure counts and the latest title in the drainer's memory, loaded once at start and updated on each row change. Add `save_notice` to every owner reply from the serving process. Show the load failure as its own line.
- [ ] 7.7 Add exact scalar coercion to `_collect_schema_issues` behind the append-and-update flag, and report `coerced`.

## 8. Tests

Write `tests/test_write_no_loss.py` on the drainer fixtures of `tests/test_write_intake.py`.

- [ ] 8.1 Inline validation: `add_plan_item` with a bad type replies "Not saved" with a kept reference; the stored arguments equal the submitted ones; redeem with the fix commits and closes the row.
- [ ] 8.2 Authorization: an owner's wire refusal is kept; the same call with an invalid credential writes no row; a delegated session writes no row; a stored row holds no `authorization_session_credential`.
- [ ] 8.3 Held candidate: an idle `add_record` refusal with hold on writes the held candidate and no intake row.
- [ ] 8.4 Busy exits: a save that the intake cannot take is kept and never queues; a busy Records undeclared value is kept, holds no candidate and does not queue.
- [ ] 8.5 No extra row: an absorbed busy retry, a queued busy save and a refused intake replay each leave no `kept` row.
- [ ] 8.6 Collapse: the same refused call sent twice leaves one row with an attempt count of 2, and both replies name it.
- [ ] 8.7 Grace: a row refused inside the wait counts after 600 s; a row written after the wait counts at once.
- [ ] 8.8 Wait: with no backlog, an `edit_record` by record id commits inside 8 s; a hold over 8 s with a backlog answers "Not saved yet", and the next read carries the notice; a refusal inside the wait is the reply.
- [ ] 8.9 Caps: four client logins with two contended saves each and one save past the per-client cap. Reads from every client still answer; the extra save answers at once and is queued. With the global cap lowered by configuration, a save past it answers at once.
- [ ] 8.10 Receipt-first: acknowledgement pending in the serving process writes the receipt before the reply; a late uncommitted refusal settles it `failed` with `committed: false` and its arguments; a request that finishes during the receipt write is settled by the caller; one attempt has one row.
- [ ] 8.11 Claim site, keyed, on stdio: a late uncommitted refusal of an abandoned request leaves one kept row; a late commit leaves none; a claim that the absorb loop deletes leaves none.
- [ ] 8.12 Completion hook, unkeyed: a late uncommitted refusal leaves a kept row with the captured arguments; a second write of the same attempt changes nothing.
- [ ] 8.13 `MUTATION_OUTCOME_UNKNOWN` at the seam: an update whose fields match ends `applied`, inferred, with its arguments; an append without its entry ends outcome unknown, and a redeem is refused.
- [ ] 8.14 Crash, in a subprocess that calls `os._exit` at the commit gate with the claim `executing`:
  - an append with no commit receipt ends `failed`, outcome unknown, with its arguments; the owner settlement settles it once;
  - an exit after the commit and its receipt ends `applied`, with no arguments and no `unsettled_writes` entry;
  - a create whose target is missing, swept inside the window, ends `failed` with `committed: false`, and a redeem runs it once;
  - the same create swept outside the window ends outcome unknown;
  - an update whose fields match ends `applied`, inferred, with its arguments;
  - the claim ends in the retry path's transition with its arguments cleared, and a resend gets the retry path's answer;
  - an intake-namespace claim and a claim named by an open receipt are skipped;
  - a sweep stopped after the row write resumes without a second row.
- [ ] 8.15 Fail-open: with the intake store held past the bound, the reply says `kept: unavailable` and the miss is counted.
- [ ] 8.16 Files: a staged file of a failed save survives past `HOLD_TTL_SECONDS`, uses no session quota and is redeemed from a new session. A busy capture that stored two of three held files leads with "Partly saved: 2 of 3", and its redeem stores only the third, with no `HELD_UPLOAD_UNAVAILABLE`.
- [ ] 8.17 Links: after the grace, a kept `save_source` row holds no never-fetched signed link and its redeem asks for the file again; a staged file stays pinned.
- [ ] 8.18 Bounds: at the row cap and at the byte cap, pinned bytes included, the reply says that the input was not kept; at both caps an eligible busy save still queues; a refused save over 4 MiB says it was too large to keep.
- [ ] 8.19 Coercion: an integer for a string field commits and reports `coerced`; a boolean for a string field stays refused; a revision does not convert stored values.
- [ ] 8.20 Redeem once: two identical redeems make one write; a different redeem during the first gets busy; a busy redeem returns the row to `kept` with no queued copy; a redeem of an applied row writes nothing; a dismissed reference answers not found; dead redeems resolve by phase, and a `claimed` row with a pruned claim waits for the owner.
- [ ] 8.21 A wire refusal with two bad fields names both; the row holds the wire form; `retry_with` uses wire names; one redeem fixes both fields.
- [ ] 8.22 Supersede: a corrected save with the same target key supersedes the kept row through the point lookup, and the row keeps its arguments, leaves `unsettled_writes` and the notice and stays in owner review. A different target leaves the row open with its check-before-redeem entry.
- [ ] 8.23 Snapshot checks: an unknown field behind the queue is refused at once and kept; an edit of a row that a queued add creates queues; with no served snapshot, the replay refuses and the row keeps its content.
- [ ] 8.24 Identity: an edit by record id and by natural key binds the current version; a stale versioned id gets `STALE_ITEM` with the current id; natural-key twins are refused with both ids; a record id wins over a natural key value; two edits of different fields both land; a plan item edit by `plan_id` binds the current version.
- [ ] 8.25 Notice: a read carries "1 save failed: <title>. See review."; a lost reply loses no notice; failed rows from an earlier release show the plural form until dismissed; a failed count load shows its own line; a read with unchanged counts opens no intake connection.
- [ ] 8.26 Confirmation: the route refuses an MCP token and a REST key, and refuses a used, expired or stale link; markup in a reason shows as text; a confirmed dismissal deletes the row and releases its files; a Cloud cell refuses a decision without the assertion; a Cloud reply names no local command.
- [ ] 8.27 Amend the existing tests in `tests/test_write_intake.py`: the "never queued" argument-refusal cases at 1374-1507, 1571 and 2389 also assert "kept"; the "nothing is held" assertion at 2381 asserts the kept reference; the busy-refusal cases at 2672 and 4851 assert the kept row. Change the tests that expect "Queued, not saved yet" at once, in `tests/test_write_intake.py` and `tests/test_collection_store_service.py`, to the wait.
- [ ] 8.28 Reference, without duplicating, the pending-batch tests for a `bulk_upsert` that ends with `unapplied` and for `COLLECTION_STORE_BASIS_MOVED` at replay.

## 9. Measurement gate

- [ ] 9.1 Measure concurrent covered saves with the drainer active on a generated 20,000-page vault, with and without early receipts mode, in argument-size buckets up to 4 MiB, with refused saves in the mix. Measure before and after on the same instrument against `ordinary-write-warm` (p95 under 1000 ms over all terminal outcomes) and `records-query` (p95 under 100 ms, notice present).
- [ ] 9.2 Count kept-write misses under the same load. Fix the bound or the store before release if they exceed 0.1% of refused covered saves.
- [ ] 9.3 Apply the gate: keep the shape inside budget; switch to synced write-ahead if it stays within the same margin; drop the claim arguments or the target lookup if either moves p95 beyond noise and name the lost coverage; measure a commit-gate marker if crash rows turn out common.

## 10. Real-model check (approved 2026-11-30)

- [ ] 10.1 Run on the built change before release, within the approved estimate of about US$5-10. Question: do the new replies ("Not saved: ... kept as ...", "Not saved yet", "Not confirmed yet" and the notice) make agents report a refused or unsettled save as done less often than today's replies, and do agents redeem correctly? Size: about 30 cases, realistic and hostile (an unexpected message, a question, a refusal, a crisis, a provider outage injected at the transport), two arms, two repeats, on the default production model. The judge runs on the subscription. Report the per-case difference with its confidence interval, and add each failure found as a permanent regression case.

## 11. Delivery

- [ ] 11.1 Add one user note under `user-notes/` that says a save now answers with its outcome, a refused save is kept and can be sent again with a correction, and a failed save shows on the next reply.
- [ ] 11.2 Archive this change with `openspec archive` after its non-optional tasks ship, and run the strict gate before and after.
