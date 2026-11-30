## Prerequisite

Archive `unify-durable-write-receipts` before this change: its version of "The intake stays off the uncontended path", "Unsettled saves stay on every reply until their state settles" and "The unsettled block names how to clear a failed save" is the base of this change's MODIFIED blocks. The pending-batch outcome work (`fix/keep-pending-batch-outcomes`) lands first: it supplies the `unapplied` result key and `COLLECTION_STORE_BASIS_MOVED` at the real race sites, which this change uses and does not specify.

## 1. Operation entries and storage

- [ ] 1.1 Add the `custody` attribute and the `target` field tuple to operation entries as data, and generate the covered set from them. Report `_BUSY_INTAKE_COMMANDS` as an existing hand-kept name list that this attribute can replace.
- [ ] 1.2 Add the intake columns and indexes: `kept` and `redeeming` states, argument form, argument digest, attempt count, target key, claim key, redeem key and owner attempt, superseded mark and pinned file bytes. Add the claim's argument and receipt vault root columns. Verify that a legacy store upgrades in place and that an older reader ignores the new states.

## 2. Kept rows at every exit

- [ ] 2.1 Write the `kept` row through one upsert keyed on scope, command and argument digest, from the seam, the claim delete site and `RenderedRefusalMiddleware`. Carry the grouped command on the typed wire refusal so the middleware sees it after authorization.
- [ ] 2.2 Keep busy saves that the intake cannot queue, the busy Records declared-value refusal and the busy file capture that answers `committed: null`. Keep queueing exactly what is queued today.
- [ ] 2.3 Store a keyed save's arguments and receipt vault root on its claim, clear them at the terminal update, and write the `kept` row before an uncommitted refusal deletes the claim.
- [ ] 2.4 Register the late-outcome callback for covered unkeyed saves that return `MUTATION_ACKNOWLEDGEMENT_PENDING`, and write the `kept` row from it for an uncommitted refusal.
- [ ] 2.5 End `MUTATION_OUTCOME_UNKNOWN` as a `failed` row marked outcome unknown, with its arguments.
- [ ] 2.6 Lead every refused covered save's reply with the "Not saved:" sentence, the reference and the `redeem_save` call, with codes in diagnostics. Lead an outcome-unknown reply with "Not confirmed:".

## 3. Dead-owner sweep

- [ ] 3.1 Move the body of `exact_commit_evidence` into one `LeaseManager` method, and call it from the invocation and from the sweep.
- [ ] 3.2 Run the sweep at start and on a 30 s timer in the serving process, and once at start in a writer process when no serving process runs. Apply the evidence, target and window rules. Never rewrite a claim.
- [ ] 3.3 Resolve `redeeming` rows whose owner lock is free from the redeem's own claim.

## 4. Redeem and settlement

- [ ] 4.1 Add `redeem_save` to the command registry and every generated surface. Merge overrides in the row's argument form, validate with the tool's own model, and run once under the derived identity. Regenerate the tool surface contract and the derived artifacts.
- [ ] 4.2 Make a typed refusal name every failing field, with what to change in each.
- [ ] 4.3 Add the `settle` decision to `decide_review_item`. Record the prepared settlement and issue the single-use confirmation link.
- [ ] 4.4 Serve the confirmation page on the personal service behind a fresh interactive owner sign-in and a form post bound to that browser transaction. Refuse MCP tokens and REST keys on that route.
- [ ] 4.5 Add `evermatter intake settle <ref>` with `--landed` and `--not-landed` on local installs.
- [ ] 4.6 Accept a Cloud settlement only with the gateway confirmation assertion. Ship the cell side behind a switch that stays off until the gateway sets the assertion.

## 5. Supersede, files and bounds

- [ ] 5.1 Compute target keys from results and from kept arguments, keep the lazy in-memory index in the serving process, and use the stat-then-point lookup in short-lived processes.
- [ ] 5.2 Pin staged files of a failed covered save, release them on redeem or dismissal, and record the kept state in the upload status record. Drop signed links from `kept` and `failed` rows when the grace ends.
- [ ] 5.3 Add `EXOMEM_KEPT_WRITE_MAX_ROWS` and `EXOMEM_KEPT_WRITE_MAX_BYTES`, the 200 ms kept-write bound, the counters for "input not kept" and `kept: unavailable`, and the alert on misses.
- [ ] 5.4 Add exact scalar coercion to `_collect_schema_issues` behind the append-and-update flag, and report `coerced`.

## 6. Fault-injection tests

Write `tests/test_write_no_loss.py` on the drainer fixtures of `tests/test_write_intake.py`.

- [ ] 6.1 Inline validation: `add_plan_item` with a bad type replies "Not saved" with a kept reference; the stored arguments equal the submitted ones; redeem with the fix commits and closes the row.
- [ ] 6.2 Authorization: an owner's wire refusal is kept; the same call with an invalid credential writes no row; a delegated session writes no row.
- [ ] 6.3 A stored row holds no `authorization_session_credential`.
- [ ] 6.4 A busy covered save that the intake cannot take gets a kept row and never queues.
- [ ] 6.5 A busy Records undeclared value gets a kept row and does not queue.
- [ ] 6.6 Timeout: the client disconnects and the server then refuses. The row is kept. With the clock past the grace, `unsettled_writes` names it; a redeem within the grace means it is never named.
- [ ] 6.7 Acknowledgement pending in the serving process: the resend gets an open receipt, the first attempt commits, the receipt settles applied and exactly one write happens.
- [ ] 6.8 Crash, in a subprocess that calls `os._exit` at the commit gate with the claim `executing`:
  - an append or update with no commit receipt ends `failed`, outcome unknown, with its arguments, and the claim is unchanged; a redeem is refused; the owner settlement settles it once;
  - an exit after the commit and its receipt ends `applied`, with no arguments and no `unsettled_writes` entry;
  - a create whose target is missing, swept inside the window, ends `failed` with `committed: false`, and a redeem runs it once;
  - the same create swept outside the window ends outcome unknown;
  - a create whose target holds the intended values ends `applied`.
- [ ] 6.9 Fail-open: with the intake store held past the bound, the reply says `kept: unavailable` and the miss is counted.
- [ ] 6.10 File batch: one of two staged files fails. Its pinned hold survives past `HOLD_TTL_SECONDS`, uses no session quota, is listed in `unsettled_writes`, and a redeem stores it. A busy file capture with `committed: null` is kept, and its redeem returns the earlier files as `already_stored`.
- [ ] 6.11 Coercion: an integer for a string field commits and reports `coerced`; a boolean for a string field stays refused; a revision does not convert stored values.
- [ ] 6.12 Late outcome on stdio: the caller's wait ends with acknowledgement pending. A later uncommitted refusal leaves a kept row with the submitted arguments; a later commit leaves no row. A busy exit that queues writes no kept row.
- [ ] 6.13 Redeem once: two identical redeems make one write; a different redeem during the first gets busy; a redeem of an applied row writes nothing; a dismissed reference answers not found; a `redeeming` row whose process died returns to `kept` or takes its claim's outcome.
- [ ] 6.14 A wire refusal with two bad fields names both; the row holds the wire form; `retry_with` uses wire names; one redeem fixes both fields.
- [ ] 6.15 Supersede: a corrected `add_record` with the same natural key supersedes the kept row, which keeps its arguments, leaves `unsettled_writes` and stays in owner review. A different natural key leaves the row open with its check-before-redeem entry.
- [ ] 6.16 Link drop: after the grace, a kept `save_source` row holds no signed link and its redeem asks for the file again.
- [ ] 6.17 A busy unkeyed save is kept; a busy queueable save writes no kept row and queues; a refusal during an intake replay leaves only the replay's failed row.
- [ ] 6.18 The confirmation route refuses an MCP token and a REST key, and refuses a used, expired or stale link.
- [ ] 6.19 Amend the existing tests in `tests/test_write_intake.py` that assert "never queued" (the argument-refusal cases at 1374-1507, 1571 and 2389) to assert "kept" too, and the busy-refusal cases at 2672 and 4851 likewise.
- [ ] 6.20 Reference, without duplicating, the pending-batch tests for a `bulk_upsert` that ends with `unapplied` and for `COLLECTION_STORE_BASIS_MOVED` at replay.

## 7. Measurement gate

- [ ] 7.1 Measure concurrent covered saves with the drainer active on a generated 20,000-page vault, in argument-size buckets up to 4 MiB, against `ordinary-write-warm` (p95 under 1000 ms, refusals included), before and after on the same instrument.
- [ ] 7.2 Apply the gate: keep the shape inside budget; switch to synced write-ahead if it stays within the same margin; drop the claim arguments or the target lookup if either moves p95 beyond noise and name the lost coverage; measure a commit-gate marker if crash rows turn out common.

## 8. Delivery

- [ ] 8.1 Add one user note under `user-notes/` that says a refused save is now kept and can be sent again with a correction.
- [ ] 8.2 Archive this change with `openspec archive` after its non-optional tasks ship, and run the strict gate before and after.

## 9. Real-model check (needs the operator's approval of its cost)

- [ ] 9.1 Do not run until the operator approves the spend. Question: does the "Not saved ... kept as ... redeem" reply make agents report a refused save as done less often than today's refusal? Size: about 30 cases, realistic and hostile (an unexpected message, a question, a refusal, a crisis, a provider outage injected at the transport), two arms, two repeats, about 120 runs on the default production model. Estimated cost: about US$5 or less at list prices (estimate, unverified). The judge runs on the subscription. Report the per-case difference with its confidence interval.
