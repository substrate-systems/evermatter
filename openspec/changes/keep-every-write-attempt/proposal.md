## Why

A knowledge save that Evermatter refuses keeps nothing today. The content survives only in the agent's context. This holds for a refusal of the typed call, for a schema or validation refusal while the vault is idle, and for a busy save that the intake cannot queue. It holds as well for a save the intake cannot store, for a busy refusal raised before queueing, and for every Planning and note refusal. An inline save that times out keeps its key and result for 600 s, never its arguments. A process that dies before the commit keeps nothing for an inline save. Fetched or held file bytes of a failed file batch are deleted, or expire after an hour with no notice.

The operator's requirement (2026-11-30) is that no save is ever lost. Every write attempt keeps its full content durably. The caller hears of the failure in the same reply whenever that reply still reaches it, and never as a bare "queued" or "saved". A failure that happens later shows in recall and in review until it is resolved. A scalar type mismatch that has one exact repair is repaired, or takes one step to repair.

## What Changes

- Keep the arguments of every refused knowledge save, after authorization, as a `kept` row in the existing intake. The refusal names the row's ref and the one call that redeems it. Authority refusals and Cloud read-only refusals keep nothing.
- Keep a busy covered save that the intake cannot queue, the busy Records declared-value refusal and a busy file capture that answers `committed: null`, as a `kept` row. The intake still queues exactly what it queues today.
- Store a keyed save's arguments on its idempotency claim until the outcome is known. A dead-owner sweep in the serving process settles an `executing` claim whose process died. It reads the commit evidence first, then the save's declared target.
- Write the kept row for a refusal that happens after the caller's wait has ended, and end `MUTATION_OUTCOME_UNKNOWN` as a failed row with its arguments.
- Add one write operation, `redeem_save`. It takes a ref and field overrides, validates the merged call with the tool's own rules and runs it once, under a new identity.
- Leave rows whose outcome is unknown to the owner. An agent can prepare the owner's review decision. Only the person can complete it.
- Let a later successful save to the same target supersede a kept row. Each covered operation declares its target fields as data on its operation entry.
- Pin the staged bytes of a failed file as a hold that counts against the kept-input caps. Drop a kept row's signed download links after the grace.
- Bound kept rows with a row cap and a byte cap per caller scope. At either cap, the reply says that the input was not kept.
- Repair a Records or Planning scalar whose conversion is exact, such as an integer sent for a string field. Report the repair as `coerced` in the reply.
- Name every failing field when a typed tool refuses a call, not only the first.

## Capabilities

### Modified Capabilities

- `busy-write-intake` owns kept rows, claim custody, the dead-owner sweep, `redeem_save`, the owner's settlement of rows with an unknown outcome, supersede by target, pinned holds and the caps.
- `records` owns exact scalar coercion on Records and Planning appends and updates.
- `command-surface` owns the typed refusal that names every failing field.

## Impact

The change reuses the intake database, its drainer, the `unsettled_writes` block, the idempotency store and held uploads. It adds columns to the intake and the idempotency claim, two intake states (`kept`, `redeeming`), a sweep timer and the public `redeem_save` tool. It changes the reply of every refused covered save. It also adds an owner confirmation step for settling rows whose outcome is unknown.

Two pieces come from the pending-batch outcome work on `fix/keep-pending-batch-outcomes`. The first is the result key `unapplied`, which ends a partly applied save as failed. The second is the retryable code `COLLECTION_STORE_BASIS_MOVED` at the real race sites. This change uses both and does not specify them again.

The metered real-model check of the "Not saved" reply waits for the operator's approval of its cost.
