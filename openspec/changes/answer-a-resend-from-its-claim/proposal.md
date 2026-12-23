## Why

A client sends a save with an idempotency key, the save lands, and the client sends the same call again. When other saves waited in the queue, or the store stayed busy, the intake took the second send as a new save. The queue then wrote the text a second time, because it replays each row under the row's own identity and never looks at the key of the first send.

The first repair asked for the key's claim before it queued a call, and let a call with a claim take its own way. Three gaps remain:

- A claim that cannot be read in time counted as "has a claim". A first send behind a queue then ran at once and passed the older saves. An older edit that waited could write over the newer one, and a remark on a page that still waited found no page.
- Two busy answers never asked for the claim: the early receipt, and the busy answer of a call with an answer budget. They still said `committed: false` and kept the input, so a redeem of that input wrote the text twice.
- A claim whose save may run again, because its outcome is not known, let the call run ahead of the queue.

## What Changes

- The intake reads the claim of a call's own key with three outcomes: free, claimed, or not read. It reads again within the intake wait when a read fails.
- Behind a queue, a call whose claim stays unread runs nothing and gets a retryable refusal with an unknown outcome. No first send passes a queued save.
- A call whose key has a finished save, or was used for other arguments, is answered from the claim, at once behind a queue and after the intake wait on a busy store.
- A call whose claim may still run waits its turn behind the queue on a receipt that settles through that claim.
- Every busy refusal of an eligible save says `committed: false` only when the key's claim was read and is free.
- A claim that is settled without a complete saved result answers with an unknown outcome, never with a retryable refusal that also says that the save committed.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: a resend of a save that landed directly is answered from its claim; a save whose claim cannot be read passes no queued save; a busy refusal never denies a save that its claim holds.

## Impact

- `src/evermatter/writer_lease.py`: `IdempotencyStore.claim_state` replaces `has_retained_claim`.
- `src/evermatter/write_intake.py`: `Admission.run` and the ways that it answers.
- Agent-facing output: `QUEUED_WRITE_STATUS_UNAVAILABLE` and `IDEMPOTENCY_KEY_REUSED` can now answer an eligible save on a busy store. No tool, argument or configuration changes.
- The change adds its own requirements and modifies none, so it can archive in any order with the open changes to `busy-write-intake`.
