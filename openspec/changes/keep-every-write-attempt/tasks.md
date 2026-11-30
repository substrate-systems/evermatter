## Prerequisite

1. Archive `unify-durable-write-receipts` before this change. Its versions of six requirements are the base of this change's MODIFIED blocks: "The intake stays off the uncontended path", "Queued saves land once, in arrival order", "An acknowledgement-pending covered save names its receipt", "Unsettled saves stay on every reply until their state settles", "The unsettled block names how to clear a failed save" and "Callers can read a queued save's outcome".
2. Land the pending-batch outcome work first. It adds the `unapplied` result key with `SAVE_INCOMPLETE`, the retryable `COLLECTION_STORE_BASIS_MOVED` and the scenario "A link value that names no page yet comes first" to the `unify-durable-write-receipts` delta. This change carries those scenarios unchanged and does not specify them again.

## 1. Operation entries and storage

- [ ] 1.1 Add `custody`, the effect kind (`create`, `append`, `update`) and the `target` field tuple to operation entries as data, and derive the covered set and the target check from them. Report `_BUSY_INTAKE_COMMANDS` as an existing hand-kept name list that `custody` can replace.
- [ ] 1.2 Add the intake columns: the `kept` and `redeeming` states, argument form, argument digest, attempt count, target key, claim key, redeem key, owner attempt and phase, superseded mark, told mark, per-file state and pinned file bytes. Add the indexes on (scope, command, argument digest), (target collection, target item key, state, scope) and the claim key. Add the claim's argument and receipt vault root columns. Verify that a legacy store upgrades in place and that an older reader ignores the new states.

## 2. Kept rows at every exit

- [ ] 2.1 Make the seam `_busy_write_intake` write every synchronous outcome through one upsert keyed on scope, command and argument digest. Carry the grouped command on the typed wire and translate refusals so `RenderedRefusalMiddleware` hands them to the seam after authorization. Write no row for an absorbed busy retry, a queued busy save, an authority refusal, an intake replay or a Records refusal that wrote a held candidate.
- [ ] 2.2 Keep busy saves that the intake cannot queue and the busy Records declared-value refusal, with no held candidate. Change the agent text `RESEND_WITH_A_DECLARED_VALUE` (`collection_refs.py:203-206`) from "Nothing was saved and nothing is held" to the kept reference and the redeem call, on every cell, Cloud included. At a cap, it says that the input was not kept and names a resend with a declared value.
- [ ] 2.3 Store a keyed save's arguments and receipt vault root on its claim, and clear them at the terminal update.
- [ ] 2.4 Mark the store request abandoned under the store condition when a caller without a receipt leaves with `MUTATION_ACKNOWLEDGEMENT_PENDING`, after it checks `done`. Write the `kept` row at the claim delete site only for an abandoned request.
- [ ] 2.5 Run a completion hook after the store request sets `done` (`collection_store/runtime.py:2302` and `:2575`). It writes the `kept` row through the same upsert for an abandonment that raced the claim site and for covered unkeyed saves.
- [ ] 2.6 Settle `MUTATION_OUTCOME_UNKNOWN` by the target check where it is safe, else as a `failed` row marked outcome unknown, with its arguments.
- [ ] 2.7 Lead each reply with its sentence: "Not saved:", "Partly saved:", "Not saved yet.", "Not confirmed yet:" and "Not confirmed:", and the not-kept forms. Put codes in diagnostics.

## 3. Commit-or-fail wait

- [ ] 3.1 Register a waiter for a row under the drainer's condition before the row's insert commits. Make `note_finished` hand each waiter of the row the replay's full in-memory result, not the compact stored outcome, through its event loop's thread-safe call. Remove a waiter that times out.
- [ ] 3.2 Render an applied result in the async layer as the reply of the caller's own request: its surface, envelope and egress filter, never the replay principal's. Fall back to the stored compact outcome and its reference when no full result is in memory.
- [ ] 3.3 After the 2 s inline absorb, queue the save, return a pending marker from the tool body to free the worker, and await settlement in the async layer up to 8 s from entry.
- [ ] 3.4 Cap waits at 2 per client login and 64 per process, as configuration. Past a cap, queue the save and answer "Not saved yet" at once.
- [ ] 3.5 Mark a row refused inside the wait as told. Make a resend that matches an open save wait on that save's row.
- [ ] 3.6 In the serving process, turn `MUTATION_ACKNOWLEDGEMENT_PENDING` and `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` into an open receipt with receipt-first ordering: write the receipt, mark the request abandoned, then check `done` under the store condition. Let a late commit settle the receipt as applied. Leave a late uncommitted refusal to the drainer's replay through `replay_key`. While the receipt's request still runs in this process, let the receipt hold the head, so the drainer waits. Make every settlement a conditional update on state and generation.
- [ ] 3.7 Keep stdio and the CLI on the synchronous busy refusal, with content kept, no wait and no notice. Keep a Cloud cell whose switch is off on today's queued reply, with no wait. Give every covered save the wait in early receipts mode.

## 4. Snapshot checks and edit identity

- [ ] 4.1 Before queueing a Records or store-owned Planning save, check unknown fields, required fields and the named row's binding against the `read_served` snapshot (`collection_store/runtime.py:1152`). Refuse only when a snapshot is served and no open save in any scope could change the answer. Extend `may_change_declaration` (`write_intake.py:366-382`) to a Records save with `new_fields` or `new_collection`. Count an open add as creating the named row when its derived item key matches or cannot be derived before replay. Skip these checks on a Cloud cell whose switch is off.
- [ ] 4.2 Resolve `edit_record.record` and `edit_plan_item.plan_item` as a versioned id, then a record id or `plan_id`, then a single-field natural key value. Take the stale-ok path of `bound_row` (`collection_refs.py:123`) instead of `ITEM_ID_IS_KEY`, and the same in `_bound_item` (`plan_memory.py:251`). Refuse natural-key twins with both ids.
- [ ] 4.3 For a record id, `plan_id` or natural key, send no item-version or container-hash guard. Bind the current row inside the writer's commit under the vault mutation boundary and apply the sent fields, with no retry loop. Run the Planning transition rule on that current item. Accept the guard-free form at the `record_memory` and `plan_memory` leaves, so MCP, REST and the CLI all reach it, and keep every sent guard exact. Keep the writer's file check (`target.source_guard`) between its read and its replace.
- [ ] 4.4 Add `record_id` and `id` to the `add_record` and `edit_record` replies, and `plan_id` and `id` to the plan item replies. Update the two field descriptions.

## 5. Dead-owner sweep

- [ ] 5.1 Move the body of `exact_commit_evidence` into one `LeaseManager` method, and call it from the invocation and from the sweep.
- [ ] 5.2 Run the sweep at start and on a 30 s timer in the serving process, and once at start in a writer process when no serving process runs. Skip intake-namespace claims and claims that an open receipt or a `redeeming` row names. For each claim, write the row, apply `_abandon_if_dead`'s transition, then clear the claim's arguments and links.
- [ ] 5.3 Implement the target check per effect kind, with the sweep window. An inferred `applied` keeps the arguments; only verified commit evidence clears them.
- [ ] 5.4 Record the redeem phase on `redeeming` rows and resolve dead redeems by phase and claim.

## 6. Redeem, settlement and dismissal

- [ ] 6.1 Add redeem as an operation of the review write command, rendered as `manage_memory` operation `review.redeem_save`. Merge overrides in the row's argument form, validate with the tool's own model, and dispatch once through `invoke_command` as the target command, under its own authorization, Cloud read-only guard and egress filter, as a keyed save with queueing off. Return a busy redeem to `kept`.
- [ ] 6.2 Make a typed refusal name every failing field, with what to change in each.
- [ ] 6.3 Add the `settle` decision and the `outcome` field to `decide_review_item`, and accept `dismiss` for intake rows. Record the prepared decision and issue the single-use confirmation link.
- [ ] 6.4 Serve the confirmation page on the personal service behind a fresh owner browser sign-in and a form post bound to it. Escape every agent-written and stored value. Refuse MCP tokens and REST keys on the route.
- [ ] 6.5 Add `evermatter intake settle <ref>` with `--landed` and `--not-landed` on local installs.
- [ ] 6.6 On a Cloud cell, keep kept rows, redeem, supersede, the caps, edit identity and coercion on from the start. Add one Cloud switch, off until the gateway sets the confirmation assertion, over the notice, the wait, the snapshot checks and preparing, settling and dismissing. While it is off, refuse a prepare, and let no Cloud reply promise settlement in Cloud Home or name a local command. With it on, accept a Cloud decision only with the assertion. The gateway assertion has no owner yet; record it as an open dependency.
- [ ] 6.7 Trim other listed tool text by at least the bytes that redeem, `settle`, `outcome` and the identity descriptions add. Regenerate the tool surface contract and the derived artifacts, and run the contract check.

## 7. Supersede, files, bounds, notice and coercion

- [ ] 7.1 Compute target keys from results and from kept arguments. Supersede through one point lookup on the target index. A short-lived process stats the intake store first.
- [ ] 7.2 Pin staged files of a failed covered save in their own private store, name them by `pinned:<id>` in the stored arguments, and resolve them on redeem under the row's scope check. Release them on redeem or dismissal, and record the kept state in the upload status record.
- [ ] 7.3 Record each file's state for a busy capture that answers `committed: null`. Redeem only the unstored files and lead with "Partly saved".
- [ ] 7.4 Drop a signed link from `kept` and `failed` rows at the grace end only when its bytes were never staged.
- [ ] 7.5 Add `EXOMEM_KEPT_WRITE_MAX_ROWS` and `EXOMEM_KEPT_WRITE_MAX_BYTES`, the 200 ms kept-write bound, the counters for "input not kept" and `kept: unavailable`, and the alert on misses. Say "too large to keep" for arguments over 4 MiB.
- [ ] 7.6 Keep per-scope counts of failed saves and of saves not confirmed in memory, with the grace deadlines of kept rows. Load them at start with one grouped count. Before each owner reply, read `PRAGMA data_version` on one open intake connection under a short lock. When it moved, start one recount off the reply path, single-flight. Let replies use the last known counts, never waiting for a recount, and mark the counts unknown only when a load or recount fails. Move a kept row into the count at its grace end without a store read. Add the count-only `save_notice`, with no title or reference, to every owner reply from the serving process. Show a failed load or recount as its own line.
- [ ] 7.7 Add exact scalar coercion to `_collect_schema_issues` behind the append-and-update flag, and report `coerced`.

## 8. Tests

Write `tests/test_write_no_loss.py` on the drainer fixtures of `tests/test_write_intake.py`.

- [ ] 8.1 Inline validation: `add_plan_item` with a bad type replies "Not saved" with a kept reference; the stored arguments equal the submitted ones; redeem with the fix commits and closes the row.
- [ ] 8.2 Authorization: an owner's wire refusal and translate refusal are kept; the same call with an invalid credential writes no row; a delegated session writes no row; a stored row holds no `authorization_session_credential`.
- [ ] 8.3 Held candidate: an idle `add_record` refusal with hold on writes the held candidate and no intake row.
- [ ] 8.4 Busy exits: a save that the intake cannot take is kept and never queues; a busy Records undeclared value is kept, holds no candidate and does not queue.
- [ ] 8.5 No extra row: an absorbed busy retry, a queued busy save and a refused intake replay each leave no `kept` row.
- [ ] 8.6 Collapse: the same refused call sent twice leaves one row with an attempt count of 2, and both replies name it.
- [ ] 8.7 Grace: a row refused inside the wait counts after 600 s; a row written after the wait counts at once.
- [ ] 8.8 Wait: with no backlog, an `edit_record` by record id commits inside 8 s; a busy `add_record` that queues and commits inside the wait returns the full reply, with `record_id` and `id`, shaped by the caller's egress filter; a hold over 8 s with a backlog answers "Not saved yet", and the next read carries the notice; a refusal inside the wait is the reply.
- [ ] 8.9 Caps: four client logins with two contended saves each and one save past the per-client cap. Reads from every client still answer; the extra save answers at once and is queued. With the global cap lowered by configuration, a save past it answers at once.
- [ ] 8.10 Receipt-first: acknowledgement pending in the serving process writes the receipt before the reply; a late uncommitted refusal settles nothing, and the drainer's replay under the same identity ends it applied or `failed` with `committed: false` and its arguments; a request that finishes during the receipt write is settled by the caller; a receipt whose request still runs holds the head, and a save queued behind it waits and answers "Not saved yet" past its wait; one attempt has one row.
- [ ] 8.11 Settler race: hold the store request at its commit, let the drainer claim the receipt, then release the commit. The save is written once, the receipt settles once as applied, and the losing conditional update changes nothing. Run it in both orders.
- [ ] 8.12 Claim site, keyed, on stdio: a late uncommitted refusal of an abandoned request leaves one kept row; a late commit leaves none; a claim that the absorb loop deletes leaves none.
- [ ] 8.13 Completion hook, unkeyed: a late uncommitted refusal leaves a kept row with the captured arguments; a second write of the same attempt changes nothing.
- [ ] 8.14 `MUTATION_OUTCOME_UNKNOWN` at the seam: an update whose fields match ends `applied`, inferred, with its arguments; an append without its entry ends outcome unknown, and a redeem is refused.
- [ ] 8.15 Crash, in a subprocess that calls `os._exit` at the commit gate with the claim `executing`:
  - an append with no commit receipt ends `failed`, outcome unknown, with its arguments; the owner settlement settles it once;
  - an exit after the commit and its receipt ends `applied`, with no arguments and no `unsettled_writes` entry;
  - a create whose target is missing, swept inside the window, ends `failed` with `committed: false`, and a redeem runs it once;
  - the same create swept outside the window ends outcome unknown;
  - an update whose fields match ends `applied`, inferred, with its arguments;
  - the claim ends in the retry path's transition with its arguments cleared, and a resend gets the retry path's answer;
  - an intake-namespace claim and a claim named by an open receipt are skipped;
  - a sweep stopped after the row write resumes without a second row.
- [ ] 8.16 Fail-open: with the intake store held past the bound, the reply says `kept: unavailable` and the miss is counted.
- [ ] 8.17 Files: a staged file of a failed save survives past `HOLD_TTL_SECONDS`, uses no session quota and is redeemed from a new session. A busy capture that stored two of three held files leads with "Partly saved: 2 of 3", and its redeem stores only the third, with no `HELD_UPLOAD_UNAVAILABLE`.
- [ ] 8.18 Links: after the grace, a kept `save_source` row holds no never-fetched signed link and its redeem asks for the file again; a staged file stays pinned.
- [ ] 8.19 Bounds: at the row cap and at the byte cap, pinned bytes included, the reply says that the input was not kept; at both caps an eligible busy save still queues; a refused save over 4 MiB says it was too large to keep.
- [ ] 8.20 Coercion: an integer for a string field commits and reports `coerced`; a boolean for a string field stays refused; a revision does not convert stored values.
- [ ] 8.21 Redeem once: two identical redeems make one write; a different redeem during the first gets busy; a busy redeem returns the row to `kept` with no queued copy; a redeem of an applied row writes nothing; a dismissed reference answers not found; dead redeems resolve by phase, and a `claimed` row with a pruned claim waits for the owner.
- [ ] 8.22 A wire refusal with two bad fields names both; the row holds the wire form; `retry_with` uses wire names; one redeem fixes both fields.
- [ ] 8.23 Supersede: a corrected save with the same target key supersedes the kept row through the point lookup, and the row keeps its arguments, leaves `unsettled_writes` and the notice and stays in owner review. A different target leaves the row open with its check-before-redeem entry.
- [ ] 8.24 Snapshot checks: an unknown field behind the queue is refused at once and kept; an edit of a row that a queued add creates queues, also when another login of the owner queued the add; a save that uses a field that a queued `add_record` declares through `new_fields` queues; an edit of a missing row queues behind an add whose item key cannot be derived; with no served snapshot, the replay refuses and the row keeps its content.
- [ ] 8.25 Identity: an edit by record id and by natural key binds the current version; a stale versioned id gets `STALE_ITEM` with the current id; natural-key twins are refused with both ids; a record id wins over a natural key value; two edits of different fields both land; a plan item edit by `plan_id` binds the current version; a status move that the newer item no longer allows is refused by the transition rule and kept; a guard-free `record_memory` update by `item_key` and a guard-free `plan_memory` update by `plan_id` land through REST and the CLI; a stale sent guard is still refused; an outside edit of a file-backed row between the writer's read and its replace refuses the save uncommitted, leaves the outside edit unchanged and keeps the save.
- [ ] 8.26 Regression of a queued edit by record id: an `edit_record` naming its row by record id queues behind a hold, another save changes the row, and the replay after the wait applies the edit's fields instead of failing with `ITEM_ID_IS_KEY`.
- [ ] 8.27 Notice: a read carries "1 save failed; see review." with no title or reference; outcome-unknown rows count as "not confirmed", apart from failed rows; a lost reply loses no notice; failed rows from an earlier release show the plural form until dismissed; a failed count load shows its own line; a dismissal through the `evermatter intake dismiss` CLI clears the notice once its recount finishes; a recount held open does not make any reply unknown; many commits during a recount start at most one more; a kept row enters the notice at its grace end; a read with unchanged counts runs no intake query beyond the change check.
- [ ] 8.28 Confirmation: the route refuses an MCP token and a REST key, and refuses a used, expired or stale link; markup in a reason shows as text; a confirmed dismissal deletes the row and releases its files; a Cloud cell refuses a decision without the assertion. With the Cloud switch off: a Cloud refusal is kept and a redeem with the correction commits once; a later save to the same target supersedes it; at the row cap the reply says the input was not kept; a busy Records declared-value refusal is kept and names the redeem call, not a local command; a busy save gets today's queued reply with no wait; a Cloud read carries no notice; a prepare is refused; no Cloud reply names review in Cloud Home or a local command; an edit by record id still binds the current row.
- [ ] 8.29 Redeem guards: a redeem whose login no longer holds the target command's grant is refused by that command's authorization and leaves the row unchanged.
- [ ] 8.30 Amend the existing tests in `tests/test_write_intake.py`: the "never queued" argument-refusal cases at 1374-1507, 1571 and 2389 also assert "kept"; the "nothing is held" assertion at 2381 asserts the kept reference; the busy-refusal cases at 2672 and 4851 assert the kept row. Change the tests that expect "Queued, not saved yet" at once, in `tests/test_write_intake.py` and `tests/test_collection_store_service.py`, to the wait.
- [ ] 8.31 Reference, without duplicating, the pending-batch tests for a `bulk_upsert` that ends with `unapplied` and for `COLLECTION_STORE_BASIS_MOVED` at replay.

## 9. Measurement gate

- [ ] 9.1 Measure concurrent covered saves with the drainer active on a generated 20,000-page vault, with and without early receipts mode, in argument-size buckets up to 4 MiB, with refused saves in the mix. Measure before and after on the same instrument against `ordinary-write-warm` for uncontended saves (p95 under 1000 ms over all terminal outcomes; contended requests are their own population) and `records-query` (p95 under 100 ms, notice present). Measure `records-query` p95 again with the notice on while other connections commit intake writes at a steady rate, CLI dismissals included.
- [ ] 9.2 Report the outcome metric for contended saves: the share that settle inside 8 s, under a generated held-store profile of repeated holds longer than the wait and one much longer hold. Report the share of misses that the drainer backoff causes (`write_intake.py:105-106`, `write_intake.py:1666`).
- [ ] 9.3 Count kept-write misses under the same load. Fix the bound or the store before release if they exceed 0.1% of refused covered saves.
- [ ] 9.4 Apply the gate: keep the shape inside budget; switch to synced write-ahead if it stays within the same margin; drop the claim arguments or the target lookup if either moves p95 beyond noise and name the lost coverage; measure a commit-gate marker if crash rows turn out common.

## 10. Real-model check (approved 2026-11-30)

- [ ] 10.1 Run on the built change before release, within the approved estimate of about US$5-10. Question: do the new replies ("Not saved: ... kept as ...", "Not saved yet", "Not confirmed yet" and the notice) make agents report a refused or unsettled save as done less often than today's replies, and do agents redeem correctly? Size: about 30 cases, realistic and hostile (an unexpected message, a question, a refusal, a crisis, a provider outage injected at the transport), two arms, two repeats, on the default production model. The judge runs on the subscription. Report the per-case difference with its confidence interval, and add each failure found as a permanent regression case.

## 11. Delivery

- [ ] 11.1 Add one user note under `user-notes/` that says a save now answers with its outcome, a refused save is kept and can be sent again with a correction, and a failed save shows on the next reply.
- [ ] 11.2 Archive this change with `openspec archive` after its non-optional tasks ship, and run the strict gate before and after.
