## Prerequisite

Use the shipped `retain-failed-write-receipts` and `scope-queued-write-receipts` contracts before enabling pre-dispatch intake. Archive `scope-queued-write-receipts` before this change: its connector disclosure requirement is the base of this change's MODIFIED block.

## 1. Receipt settlement

- [ ] 1.1 Apply current caller authority to polling and terminal release. Verify that another client or login gets the same response for a known and a missing reference and that revocation withholds the data.
- [ ] 1.2 Prove the existing receipt lookups and dispatcher fence establish exclusive ownership before new acceptance. Verify takeover and rollback against a competitive inline claim, a previous unresolved terminal, and a matching resend after expiry.

## 2. Durable admission

- [ ] 2.1 Submit covered replay-safe owner writes to the existing intake before dispatch. Exercise a public MCP Records append and `add_observation`. Verify ordered validation, same-reference retries, an unavailable intake, and process exit before response or during application.
- [ ] 2.2 Route public MCP `save_source` calls with attachments through admission after input custody is proven. Verify expiry, restart, mixed acquisition, and a competing resend with the same bytes. Verify that a fully refused batch creates no receipt and that a save already taken retains its reference when the reply deadline passes.
- [ ] 2.3 Bound open work per vault. Verify expiry and removal of retained input do not let a full queue oversubscribe.
- [ ] 2.4 Compare public admission during an occupied store, on a warm idle store, and at full backlog on the 8,000-page fixture. Include an attached Source batch near the configured byte cap. Verify admitted writes with owned inputs stay below one second p95. Record queue age, refusals, concurrent reads, settlement, and projection durations.

## 3. Caller visibility

- [x] 3.1 Add bounded disclosure to recall, direct reads, and search. Verify two conversations under one login, a guessed reference from another account, a pending creation, and an unreadable intake.
- [x] 3.2 Verify the handover to the existing committed overlay and the removal of failed writes. Exercise both outcomes over MCP with the durable projection delayed.
- [ ] 3.3 Teach the public tool contract to check the same reference until it settles. Prove with a real model that accepted, failed, and unknown results do not lead to duplicate writes or canonical claims. Obtain spend authority before any metered run.

## 5. Failure visibility

- [x] 5.1 Leave refusals that read vault state to the replay on the fetched Source path. Keep the argument-only and declared value refusals immediate. Verify that a Source whose sensitivity class the vault declares only after acceptance is accepted and then applied.
- [x] 5.2 Replace the once-only failure notice with an `unsettled_writes` block on every recall reply, and every reply to a save the intake admits, read from the intake on each reply. Verify own saves stay named until applied or dismissed, a reply that timed out loses nothing, another owner login sees only a count, and an unreadable intake shows unknown.
- [x] 5.3 List failed saves newest first with a continuation in the local intake command and the owner's queued-write review. Verify that open saves keep their queue positions, a page cut at its limit reports the total, and the continuation repeats no save.
- [x] 5.4 Answer a covered save that meets `MUTATION_ACKNOWLEDGEMENT_PENDING` with the receipt of a save that settles through the earlier claim. Verify the reference settles to the first claim's outcome without a second write.
- [x] 5.5 End the save at the head of the queue as failed when retryable refusals have held it longer than `EXOMEM_WRITE_INTAKE_HEAD_WAIT_SECONDS` (default 30 minutes) of service run time, keeping its input. Verify that a dependency down longer than the wait fails the head save with its input kept and the next save applies, that neither a service stop nor a wall-clock jump longer than the wait ends the head save, and that a matching resend of a give-up with no effect queues it again under the same reference, behind saves accepted after the give-up, while one with an unknown commit returns its failure.
- [x] 5.6 Count a failed save's kept originals against the byte cap until it is dismissed; a re-send returns the failed receipt until then, unless it queues a give-up with no effect again. Verify that they refuse a new over-cap save until the dismissal, after which the same save fits.
- [x] 5.7 Retry the files of an accepted Source batch that the boundary refused after others were stored, from their kept originals and on the same receipt. Keep each file's outcome on the receipt, on every failed ending too, and store no file twice. Verify end to end with an eight-file batch that stores three and fails five: the outcomes survive past the replay record's window, the kept originals stay charged, and the five land once the boundary frees. Verify that a retry that crashes after its commit gate still names the three stored files and reports the rest as unconfirmed.
- [x] 5.8 End such a batch failed after the head wait, or after a later attempt that fails before it writes anything, with each file's outcome and a proved effect. Let a matching resend after the head wait queue the refused files again on the same receipt. Verify that its dismissal needs no effect check and releases the kept originals, that a login that ends before the retry still leaves the stored files named, that a batch that stores one file per attempt ends after one head wait, and that a resend stores only the refused files.
- [ ] 5.9 Switch managed fetched Source batches to `accept` by default. Acceptance needs `EXOMEM_EARLY_WRITE_RECEIPTS=1` (`server.py`), so turn early receipts on by default too. Do this only after tasks 1.1, 1.2, 2.1, 2.2, 2.3, 2.4 and 4.1 are done, and after a release that carries the manifest reader has shipped.
- [x] 5.10 Measure the block's added cost on warm recall: time warm `activate_context` through the governed dispatcher as one owner login, with the `unsettled_writes` block switched on and off within one process, on the same generated vault and intake: five owner logins, 10,000 failed saves spread across them, and 100 queued saves. `scripts/recall_latency_gate.py` cannot see the block, because it calls `op_ask_memory` directly and only an `activate_context` reply through the dispatcher carries the block. Pass when the block adds at most 10 ms to warm recall p95 and its own read stays at or under 10 ms p95. The repository records no product-wide load target; the recorded recall budget is warm `activate_context` p95 of at most 1,000 ms (`conversation-aware-activation`). 10 ms is 1% of that budget and a tenth of the block's own 100 ms read bound, past which a reply shows the block unknown. Outcome: the block stayed within both limits on that data.
- [x] 5.11 Settle a save whose reply names rows or files that it did not apply (`unapplied`) as failed with `SAVE_INCOMPLETE`, keeping its arguments. Verify a queued `bulk_upsert` that skips a row, one whose reply outgrows the outcome budget, an old Source receipt with one expired handle, and the `unapplied` key on the inline reply.
- [x] 5.12 Refuse a save whose prepared basis another write or a native edit moved with retryable `COLLECTION_STORE_BASIS_MOVED`, and keep `COLLECTION_STORE_INPUT_CHANGED` final for a changed request or store. Verify that a queued save whose basis moved applies on a later attempt.

## 4. Integration

- [ ] 4.1 Exercise accepted, committed, and failed responses on the installed candidate in disposable state. Verify old canonical identities, non-attachment receipts, and old raw-handle rows with live or expired handles and with interrupted effects. With acceptance off after rollback, match a handle renewed for the first time, drop the reply, expire the handle, and retry it.
- [ ] 4.2 Audit scope on all list and notice surfaces. Prove issuer-backed origin revocation before extending acceptance to a Cloud ingress.
