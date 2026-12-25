## Why

A client sends a save with an idempotency key, the save lands, and the client sends the same call again. When other saves waited in the queue, or the store stayed busy, the intake took the second send as a new save. The queue then wrote the text a second time, because it replays each row under the row's own identity and never looks at the key of the first send.

The first repair asked for the key's claim before it queued a call, and let a call with a claim take its own way. Four gaps remain:

- A claim that cannot be read in time counted as "has a claim". A first send behind a queue then ran at once and passed the older saves. An older edit that waited could write over the newer one, and a remark on a page that still waited found no page.
- Two busy answers never asked for the claim: the early receipt, and the busy answer of a call with an answer budget. They still said `committed: false` and kept the input, so a redeem of that input wrote the text twice.
- A claim whose save may run again, because its outcome is not known, let the call run ahead of the queue.
- A claim that proves a commit without a complete result was answered as if nobody knew.

## What Changes

- The intake reads the claim of a call's own key and repeats a failed read within the intake wait and the call's answer budget, or for a short moment if they are spent. "Not read" is an answer of its own.
- A call whose claim stays unread is queued to run through that claim. In its turn it runs once, or is answered from the claim if the save landed. It passes no save that waits, and no save is lost or stored twice because of the missed read.
- A call whose claim has an unknown outcome, and that nothing runs any more, runs in its turn in the same way.
- A call whose claim still runs waits behind the queue on a receipt that settles through that claim.
- A call whose key has a finished save, or was used for other arguments, is answered from the claim, at once behind a queue and after the intake wait on a busy store.
- Every busy refusal of an eligible save says `committed: false` only when the key's claim was read and is free, also when the queue is full. A claim that proves a commit answers `committed: true`.
- A save that waits on an unread or unknown claim says `committed: null` in each answer until that claim has been asked, also when the queue gives it up.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: a save whose claim cannot be read is queued through that claim; a resend of a save that landed directly is answered from its claim; a call with an open claim waits its turn; a busy refusal never denies a save that its claim holds.

## Impact

- `src/evermatter/writer_lease.py`: `IdempotencyStore.claim_state` replaces `has_retained_claim`, the replay of a queued save can end an unknown claim, and an unknown claim stands again when the run that replaced it wrote nothing.
- `src/evermatter/write_intake.py`: `Admission.run`, the ways that it answers, and one more column on a row that runs through a claim. A store gets the column with its first receipt that names a claim, and an earlier release that ignores it runs the row through the same claim, or ends it as not confirmed.
- `src/evermatter/write_intake_kept.py`: `claim_hold` leaves out the row that asks.
- Agent-facing output: `WRITE_INTAKE_BUSY` can say `committed: null`. `QUEUED_WRITE_STATUS_UNAVAILABLE`, `IDEMPOTENCY_KEY_REUSED` and `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` can now answer an eligible save on a busy store. No tool, argument or configuration changes.
- Standing rules of `busy-write-intake` that queue a busy save at once, treat another payload under a key as a different save, keep a refused input, or refuse a condemned save before it is queued now yield to the claim. So do the rules of `keep-every-write-attempt` that a receipt runs the write again after an uncommitted claim, and that a covered save answers within the answer budget: the last reads of the claim can take a short moment more. The rule of `settle-unknown-save-outcomes` that an unknown claim ends when its call runs and the rule of `mutation-terminal-contract` on when a commit is uncertain yield too. The change says so in requirements of its own and rewrites none of those requirements, because open changes rewrite some of them. It can therefore archive in any order with them.
