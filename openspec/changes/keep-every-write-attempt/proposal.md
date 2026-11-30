## Why

A knowledge save that Evermatter refuses keeps nothing today. The content survives only in the agent's context. This holds for a refusal of the typed call, for a schema or validation refusal while the vault is idle, and for a busy save that the intake cannot queue. It holds as well for a save the intake cannot store, for a busy refusal raised before queueing, and for every Planning and note refusal. An inline save that times out keeps its key and result for 600 s, never its arguments. A process that dies before the commit keeps nothing for an inline save. Fetched or held file bytes of a failed file batch are deleted, or expire after an hour with no notice.

A busy save that the intake queues answers at once with a receipt, so the agent has to poll for the outcome. A save that is accepted and then fails at apply time tells the agent late, and an agent that sees saves fail late uses them less. A queued edit that names a row by its record id fails at replay with `ITEM_ID_IS_KEY`, and one that spells the versioned row id as JSON text fails with `ITEM_NOT_FOUND`. The agent hears of either only in a later block on a save or recall reply. Reads carry no sign of a failed save.

The operator's requirements (2026-11-30) are:

- No save is ever lost. Every write attempt keeps its full content until it is applied, superseded or dismissed.
- A save returns its real outcome before the tool returns, in under a second at p95: committed, or refused with the exact reason. An overloaded store answers busy with a retry hint and keeps the input, instead of accepting a save and failing it later. Normal use needs no queue positions, replay identities, row versions or polling.
- A failure that the caller did not hear of in its reply shows on the caller's next reply, reads included.
- A trivial mistake repairs itself, such as an exact scalar mismatch.
- An edit names its row by its versioned row id and keeps the stale-edit check. The change `make-agent-calls-hard-to-misuse` refuses a bare record key before anything queues and puts the versioned row id in add and edit replies. This change builds on it and does not specify either rule; it merges first.

## What Changes

- Keep the arguments of every refused knowledge save, after authorization, as a `kept` row in the existing intake. The refusal names the row's reference and the one call that redeems it. A typed tool's wire and translate refusals are kept too. Authority refusals, delegated sessions and Records refusals that write a held candidate keep nothing.
- Let one writer, the write-intake seam, record every synchronous exit. Absorbed busy retries, queued busy saves and intake replays write no extra row.
- In the serving process, answer every covered save with its own outcome within an answer budget W of 1000 ms from entry, holding no tool worker. The outcome is applied (the save's full reply, rendered for the caller's own request), refused with its reason, or busy. A busy answer is a refusal and never an acceptance: it keeps the input and carries a retry hint (`COLLECTION_STORE_BUSY`, `retry_after_ms`, in the existing refusal envelope).
- Answer busy at once when waiting cannot help: the wait cap of 2 per client login or 64 in total is full, or the boundary has been held longer than W. When W ends and a queued save's store request has not started, withdraw its row so the drainer never applies it. Wait for a started request up to a ceiling of 3000 ms from entry. No covered save applies after its call answered refused or busy.
- Retry a queued row with a live waiter when the boundary frees, not on the drainer's backoff. Let an identical resend that commits settle its kept row as applied.
- Leave explicit heavy work, fetched multi-file Source batches and file uploads, on its progress receipts.
- Turn `MUTATION_ACKNOWLEDGEMENT_PENDING` and `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` into an open receipt that the wait up to the ceiling resolves. The reply "Not confirmed yet" stays for a started request that outlives the ceiling. The receipt is written first, and it has one settler: a late commit settles it, and an uncommitted refusal leaves it to the drainer's replay.
- Check unknown fields, required fields and the named row against the served snapshot before a save queues, when no open save in any scope could change the answer.
- Keep `edit_record.record` and `edit_plan_item.plan_item` as strings that name a row by its versioned id, under today's strict guard. When one names no row and is the JSON text of an object with the profile's item id key and `item_version`, it binds as that versioned id, under the same guard. Text with the id key alone reads as that key. Any other key, or an object at the wire, is refused with the accepted form and kept. An identity error that the snapshot proves fails before queueing, and the save is kept. A redeem never writes a version into a kept edit that named its row by a key alone: the reply's redeem call leaves the `record` or `plan_item` override for the agent to fill with the row's current `id`, and the redeem commits only if the row is unchanged since it was kept.
- Store a keyed save's arguments on its idempotency claim until the outcome is known. A dead-owner sweep settles an `executing` claim whose process died, by the commit evidence first and then by a target check that each operation's declared effect kind defines.
- Add redeem as the operation `review.redeem_save` of `manage_memory`. It takes a reference and field overrides, validates the merged call with the tool's own rules and runs it once as the target command, under that command's own guards. It never queues. A redeemed edit applies only to the version that it was kept on, through the guard arguments that its operation entry declares; overrides cannot change a guard. When the target changed since, the redeem writes nothing and shows the current values that the caller may read.
- Leave rows whose outcome is unknown to the owner. An agent prepares a settlement or a dismissal through `decide_review_item`. Only the person completes it, on the personal confirmation page or with the local command.
- Let a later successful save to the same target supersede a kept row, found by one indexed point lookup.
- Pin the staged bytes of a failed file. A busy capture that stored some files says "Partly saved" and redeems only the rest.
- Put a one-line notice on every owner reply from the serving process, reads included. It counts failed saves and saves not confirmed, and names no title.
- Bound kept rows with a row cap and a byte cap per caller scope (by default 64 rows and 64 MiB) and a total per cell (256 rows and 256 MiB). Crash and outcome-unknown rows with arguments count too, and kept rows charge nothing to the queue's admission caps. Superseded rows leave the row caps; their bytes count until dismissed. At any cap, the reply says that the input was not kept, and the owner's notice says "Kept saves are full; review them to keep new ones." Personal installs and Cloud cells alike keep content until it is applied, superseded or dismissed; nothing is deleted by age. Until the person's review exists on Cloud, only a redeem or a supersede closes a Cloud row, so stranded scopes can fill a Cloud cell's total and later refusals there keep nothing.
- Repair a Records or Planning scalar whose conversion is exact. Report the repair as `coerced` in the reply.
- Name every failing field when a typed tool refuses a call, not only the first.
- On Cloud cells, keep refused saves, redeem and supersede, and give busy saves the answer budget and the busy refusal, from the start. Hold the notice, the new snapshot checks, settlement and dismissal behind one Cloud switch until the gateway can confirm the person's decision.

## Capabilities

### Modified Capabilities

- `busy-write-intake` owns kept rows, the answer budget with its busy refusal, withdrawal and ceiling, open receipts for uncertain outcomes, snapshot checks before queueing, claim custody, the dead-owner sweep, redeem, the owner's settlement and dismissal, supersede by target, pinned holds, the notice and the caps.
- `records` owns exact scalar coercion and the JSON-text reading of a Records edit reference.
- `planning` owns the JSON-text reading of a plan item edit reference.
- `command-surface` owns the typed refusal that names every failing field.

## Impact

The change reuses the intake database, its drainer, the `unsettled_writes` block, the idempotency store and held uploads. It adds:

- columns on the intake and the idempotency claim;
- two intake states (`kept`, `redeeming`) and a superseded mark;
- a settlement signal from the drainer to waiting calls, and a wake of waiting rows when the boundary frees;
- a withdrawal of a queued row at the end of the answer budget;
- a sweep timer;
- one operation on `manage_memory`, one decision on `decide_review_item` and the `save_notice` reply field.

It changes the reply of every refused covered save and of every contended save. A contended save now answers within W, or within the ceiling when its request has started, and never answers that it is queued. The measurement gate reports the time to answer, the busy share and one client's effect on another against the write budget.

Two pieces come from the pending-batch outcome work, specified in the `unify-durable-write-receipts` delta. The first is the result key `unapplied`, which ends a partly applied save as failed. The second is the retryable code `COLLECTION_STORE_BASIS_MOVED`. This change uses both and does not specify them again.

The operator approved the real-model check of the new replies on 2026-11-30, at an estimated US$5-10.
