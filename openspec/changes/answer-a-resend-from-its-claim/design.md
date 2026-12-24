## Context

A keyed save has a claim: one row of the idempotency store with the digest of its arguments, its state and its result. The call's own way looks at the claim, answers a finished save from it, refuses a key with other arguments, and runs the call again when the claim's outcome is not known and no row holds it.

The queue replays a row under the row's own identity. A row can also carry the key and the digest of the caller's claim. The drainer then replays the call through that claim. Until now only a receipt of a call whose claim still ran carried them, and it settles from the claim without running the call.

## Goals / Non-Goals

**Goals:**

- One save per key, whichever way answers the resend.
- No save that the queue covers passes a save that was queued before it.
- No answer denies a save that landed.

**Non-Goals:**

- A key that another process claims after the look found it free. The queue runs that call under the row's own identity.
- A save that the intake does not cover, and a save while the synchronous answer is on. The first keeps its busy answer. The second runs past the queue by its own contract.

## Decisions

### 1. A save with an unread claim is queued through that claim

The read is bounded, because it must not hold the call behind the writer that keeps the store busy. A read that fails says nothing about the key. It is repeated until the intake wait ends, and at least for a short time when no wait is left.

Taking "not read" for "claimed" passes older saves. Taking it for "free" stores a save twice. The row instead carries the caller's key and digest, starts as not committed, and is marked as one that may run. In its turn the replay asks the claim, when the store is free: a free claim runs the save, a finished one answers it, and other arguments refuse it. The same holds for a claim that another process makes while the row waits.

Alternatives:

- Refuse the call and queue nothing. No order of saves goes wrong, but a loaded process loses saves of clients that do not send again, and a claims file that cannot be opened refuses every save behind a queue.
- Queue it under the row's own identity. That is the fault that this change repairs.

Three rules make the row safe:

- The claim's age is judged at the acceptance, by the retry window of the call. The replay of a queued save otherwise judges it by a longer window, and would answer a text that the owner saved again on purpose from its old claim.
- A stop before the commit could begin leaves an open claim without an owner. The replay ends it and runs the save, as the call's own way does. After that point the row only settles, and may end as not confirmed.
- A refusal ends with the row. It is removed from the caller's key, because the call's own way repeats a stored refusal and never replaces it.

### 2. Only a claim that cannot run passes the queue

A claim that is finished, refused or bound to other arguments answers without a run, so its answer needs no turn. Behind a queue the other claims wait:

- Its save still runs: the call gets a receipt that settles through the claim and never runs. If that save ends without a commit, the receipt ends as not confirmed.
- Its outcome is unknown and nothing runs it: the call is queued as in decision 1 and runs in its turn, unless a row holds the claim. Its reply names the possible second copy.

Without a queue nothing can be passed, and a call with either claim takes its own way as before. If the store then stays busy, a call with an unknown claim is queued as in decision 1. A queue can also form while the call waits; the call then follows the rule for a queue.

The claim is read only after the store proved busy or a queue exists, so a save on a free store pays for no extra read. A resend that meets a busy store without a queue therefore answers after the intake wait, not after the longer wait of its own way.

### 3. A busy answer asks the claim

The ways that end in a busy refusal without queueing are the answer budget, an append to a file in the managed inventory, and an intake that is switched off. Each of them asks for the claim before it repeats the refusal, and an answer budget also ends these reads. A free key keeps `committed: false`, and the input is kept as before. A complete saved result answers that an identical save already landed. Other arguments answer `IDEMPOTENCY_KEY_REUSED`.

A claim that proves a commit answers the committed-uncertain error, as the mutation terminal contract asks, and tells the caller to keep the key. An unread claim answers a retryable refusal with an unknown outcome, which says that this send saved nothing. Neither keeps the input, because its redeem could write the save twice.

### 4. An expired claim is free

The call's own way deletes an expired claim before it compares arguments. The look does the same, so an expired key with other arguments queues as a first send instead of running ahead.

## Risks / Trade-offs

- [The retry window of a landed save ends while the row waits, and another save removes the expired claim] → The save is stored twice. This needs an unread claim of a landed save and a queue that waits longer than the rest of the window.
- [Other arguments under a key whose claim was unread are refused only in their turn] → The receipt names the refusal and keeps the input.
- [The queue's file cannot be written] → A save with a free claim still runs at once, as before. One with an unread claim is refused, because it could pass the saves that wait. When the state of the queue cannot be read, it counts as empty, as before.
- [A refusal with an unknown outcome keeps no input] → The refusal says that nothing was saved and asks for the same call again.
