## Why

The write intake applies queued saves strictly in acceptance order across every login. When one login, such as a bulk agent, has queued many saves, a save from another login waits behind all of them, even when it touches nothing they touch.

On a personal install the synchronous answer (`EXOMEM_SYNCHRONOUS_SAVE_ANSWER`) is off by default, and it stays off until its own gate in `keep-every-write-attempt` passes. While it is off, a contended interactive save queues. Once it is on, heavy work and early receipts still queue. A login's backlog of observation adds then holds another login's note save for as long as the backlog takes to drain.

Three parts of the drainer assume one global order:

- The claim reads the oldest open save of the whole store.
- The head wait remembers one held save. When two logins' saves alternate, each claim of the other save restarts the wait, so neither save ever gives up.
- The count of failed refusal lookups remembers one save in the same way.

A second defect shows in every reply's `unsettled_writes` block. A queued save that failed stays listed as "not confirmed" after the same login saved the corrected content to the same target. The agent is then told to treat a save that succeeded as unconfirmed, and it either contradicts the save or sends the content twice. The cause: a failed queued row has no target key, and `settle_resend` reads only rows that kept their input (`kept_custody = 1`). The failed save must not be closed. Its content may differ from what the later save wrote, and the owner has to see it until it is dismissed.

## What Changes

- The drainer takes turns between logins. A login is a receipt scope, the key that the intake already records for each save. Saves of one login still apply in acceptance order.
- A save runs before an earlier save of another login only when the earlier save is an append and the later save is an append or a create. The effect is the one that the operation entry already declares (`Custody.effect`), recorded at acceptance. A save that may change a declaration, such as an `add_record` that makes a collection, counts as an update, except an append that declares only the field of its row's privacy label, and so does an append that pins its container's version. Every other pair keeps today's order: nothing runs before another login's earlier create or update, an update runs before nothing, and a save with no declared effect keeps strict order.
- The head wait and the refusal-lookup limit count per save.
- A store whose receipt-scope index is not ready yet drains in acceptance order, as today.
- A queued create or update that failed with nothing committed records its exact target key. When the same login later commits a save of that key, the failed save stays failed and listed, and its `unsettled_writes` entry gains `later_save: true`. The summary names it in its own sentence: a later save wrote the same target, so check that it holds this content and send only what is missing. The summary no longer counts it as "not confirmed"; the `failed` total still does.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: queued saves take turns between logins where their declared effects allow it; the head wait counts per save; a failed queued save names a later save of its target.

## Impact

- `src/evermatter/write_intake.py`: the claim, the head wait, the refusal-lookup count, the effect column and index, and the `unsettled_writes` wording.
- `src/evermatter/write_intake_kept.py`: the target key of a failed queued save, its lookup when a later save commits inline or from the queue, its per-scope count, and clearing the mark when the save queues again.
- `src/evermatter/operation_entries.py`: `Custody.pins`, the arguments that pin an append's container version.
- `src/evermatter/writer_lease.py`: a committed save settles the intake rows it answers before its reply reads `unsettled_writes`, so the resend's own reply already names the answered save.
- Agent-facing output: `unsettled_writes` entries can carry `later_save: true`, and the block's summary gains one sentence. No tool, argument or configuration changes.
- This change archives after `unify-durable-write-receipts` and `keep-every-write-attempt`, which add or modify the requirements it modifies.
