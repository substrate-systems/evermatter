## Why

A knowledge save that Evermatter refuses keeps nothing today. The content survives only in the agent's context. This holds for a refusal of the typed call, for a schema or validation refusal while the vault is idle, and for a busy save that the intake cannot queue. It holds as well for a save the intake cannot store, for a busy refusal raised before queueing, and for every Planning and note refusal. An inline save that times out keeps its key and result for 600 s, never its arguments. A process that dies before the commit keeps nothing for an inline save. Fetched or held file bytes of a failed file batch are deleted, or expire after an hour with no notice.

A busy save that the intake queues answers at once with a receipt, so the agent has to poll for the outcome. A queued edit that names a row by its stable id fails at replay, and the agent hears of it only in a later block on a save or recall reply. Reads carry no sign of a failed save.

The operator's requirements (2026-11-30) are:

- No save is ever lost. Every write attempt keeps its full content until it is applied, superseded or dismissed.
- A save commits or fails before the tool returns. Normal use needs no queue positions, replay identities, row versions or polling.
- A failure that the caller did not hear of in its reply shows on the caller's next reply, reads included.
- A trivial mistake repairs itself: an exact scalar mismatch, and an edit that names a row by its stable id or natural key.

## What Changes

- Keep the arguments of every refused knowledge save, after authorization, as a `kept` row in the existing intake. The refusal names the row's reference and the one call that redeems it. A typed tool's wire and translate refusals are kept too. Authority refusals, delegated sessions and Records refusals that write a held candidate keep nothing.
- Let one writer, the write-intake seam, record every synchronous exit. Absorbed busy retries, queued busy saves and intake replays write no extra row.
- In the serving process, wait up to 8 s from entry for the save's own outcome, holding no tool worker. The wait has a cap of 2 per client login and 64 in total. A success inside the wait is the save's full reply, rendered for the caller's own request. A save that cannot settle in time answers "Not saved yet", and its outcome reaches the caller on its next call.
- Turn `MUTATION_ACKNOWLEDGEMENT_PENDING` and `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` into an open receipt that the same wait resolves. The receipt is written first, and it has one settler: a late commit settles it, and an uncommitted refusal leaves it to the drainer's replay.
- Check unknown fields, required fields and the named row against the served snapshot before a save queues, when no open save in any scope could change the answer.
- Let `edit_record` and `edit_plan_item` name a row by its versioned id, its stable id or a single-field natural key. For the last two, the writer binds the current version inside its commit, and edits land field by field with the later write winning. `edit_record.record` and `edit_plan_item.plan_item` stay strings. When one names no row and is the JSON text of an object with the profile's item id key and an optional `item_version`, it binds like the item id, or under the strict guard when it states a version. Any other key, or an object at the wire, is refused with the accepted forms and kept. An identity error that the snapshot proves fails before queueing, and the save is kept. Add and edit replies carry the stable id and `id`.
- Store a keyed save's arguments on its idempotency claim until the outcome is known. A dead-owner sweep settles an `executing` claim whose process died, by the commit evidence first and then by a target check that each operation's declared effect kind defines.
- Add redeem as the operation `review.redeem_save` of `manage_memory`. It takes a reference and field overrides, validates the merged call with the tool's own rules and runs it once as the target command, under that command's own guards. It never queues. A redeemed edit applies only to the version that it was kept on, through the guard arguments that its operation entry declares; overrides cannot change a guard. When the target changed since, the redeem writes nothing and shows the current values that the caller may read.
- Leave rows whose outcome is unknown to the owner. An agent prepares a settlement or a dismissal through `decide_review_item`. Only the person completes it, on the personal confirmation page or with the local command.
- Let a later successful save to the same target supersede a kept row, found by one indexed point lookup.
- Pin the staged bytes of a failed file. A busy capture that stored some files says "Partly saved" and redeems only the rest.
- Put a one-line notice on every owner reply from the serving process, reads included. It counts failed saves and saves not confirmed, and names no title.
- Bound kept rows with a row cap and a byte cap per caller scope (by default 64 rows and 64 MiB) and a total per cell (256 rows and 256 MiB). Crash and outcome-unknown rows with arguments count too, and kept rows charge nothing to the queue's admission caps. Superseded rows leave the row caps; their bytes count until dismissed. At any cap, the reply says that the input was not kept, and the owner's notice says "Kept saves are full; review them to keep new ones." Pending an operator decision, a Cloud cell deletes kept, superseded, failed and outcome-unknown rows 30 days after they were kept, failed or last resent, until the person's review exists there, and says "kept until <date>". That narrows the retention decision on Cloud. Personal installs keep content until dismissed.
- Repair a Records or Planning scalar whose conversion is exact. Report the repair as `coerced` in the reply.
- Name every failing field when a typed tool refuses a call, not only the first.
- On Cloud cells, keep refused saves, redeem and supersede from the start. Hold the notice, the wait, the new snapshot checks, settlement and dismissal behind one Cloud switch until the gateway can confirm the person's decision.

## Capabilities

### Modified Capabilities

- `busy-write-intake` owns kept rows, the commit-or-fail wait, open receipts for uncertain outcomes, snapshot checks before queueing, claim custody, the dead-owner sweep, redeem, the owner's settlement and dismissal, supersede by target, pinned holds, the notice, the caps and the Cloud expiry.
- `records` owns exact scalar coercion, edit identity for Records, the guard-free `record_memory` update and the ids in Records replies.
- `planning` owns edit identity for plan items, the guard rule of Planning mutations and the ids in plan item replies.
- `command-surface` owns the typed refusal that names every failing field.

## Impact

The change reuses the intake database, its drainer, the `unsettled_writes` block, the idempotency store and held uploads. It adds:

- columns on the intake and the idempotency claim;
- two intake states (`kept`, `redeeming`) and a superseded mark;
- a settlement signal from the drainer to waiting calls;
- a sweep timer;
- one operation on `manage_memory`, one decision on `decide_review_item` and the `save_notice` reply field.

It changes the reply of every refused covered save and of every contended save. A contended save may now take up to 8 s to answer; the measurement gate reports that cost against the write budget.

Two pieces come from the pending-batch outcome work, specified in the `unify-durable-write-receipts` delta. The first is the result key `unapplied`, which ends a partly applied save as failed. The second is the retryable code `COLLECTION_STORE_BASIS_MOVED`. This change uses both and does not specify them again.

The operator approved the real-model check of the new replies on 2026-11-30, at an estimated US$5-10.
