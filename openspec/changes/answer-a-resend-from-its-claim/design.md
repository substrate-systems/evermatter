## Context

A keyed save has a claim: one row of the idempotency store with the digest of its arguments, its state and its result. The call's own way looks at the claim, answers a finished save from it, refuses a key with other arguments, and may run the call again when the claim's outcome is not known or its owner is gone.

The queue replays a row under the row's own identity. A row can carry the key of a claim; the drainer then replays the call through that claim, and a claim of unknown outcome ends the row as not confirmed instead of running it.

## Goals / Non-Goals

**Goals:**

- One save per key, whichever way answers the resend.
- No save passes a save that was queued before it.
- No answer denies a save that landed.

**Non-Goals:**

- A key that another process claims between the look and the queueing.
- Asking for the claim when the queue runs a row. The row stores no key of an earlier claim, so this needs a new column and belongs to its own change.
- A save that the intake does not cover. Its busy answer stays as it is.

## Decisions

### 1. The claim read has three outcomes

The read is bounded, because it must not hold the call behind the writer that keeps the store busy. A read that fails says nothing about the key. It is repeated until the intake wait ends, and at least for a short time when no wait is left.

Taking "not read" for "claimed" passes older saves. Taking it for "free" stores a save twice. So behind a queue neither is taken: nothing runs, nothing is queued, and the refusal is retryable with an unknown outcome. The client's next send reads the claim again. The cost of a wrong refusal is one more send. The cost of either guess is a lost edit or a second copy.

### 2. Only a claim that cannot run passes the queue

A claim that is finished, refused or bound to other arguments answers without a run, so its answer needs no turn. A claim that is still running, or whose outcome is not known, may lead to a run. Behind a queue such a call gets a receipt instead, and the row carries the claim's key. The drainer settles it in its turn.

Without a queue nothing can be passed, and the call takes its own way as before.

A queue can form while a call without a queue waits for a busy store. The call then follows the rule for a queue.

The claim is read only after the store proved busy or a queue exists, so a save on a free store pays for no extra read. A resend that meets a busy store without a queue therefore answers after the intake wait, not after the longer wait of its own way.

### 3. A busy answer asks the claim

Three ways end in a busy refusal without queueing: the early receipt, the answer budget, and a store that stays busy to the end. Each of them asks for the claim before it repeats the refusal. A free key keeps `committed: false`, and the input is kept as before. A complete saved result answers that an identical save already landed. Other arguments answer `IDEMPOTENCY_KEY_REUSED`. Anything else, also a claim that is not read, answers with an unknown outcome and keeps no input.

The mutation terminal contract allows `MUTATION_BUSY` only when nothing was committed. A claim that committed without a complete result therefore answers with the retryable status refusal, not with `MUTATION_BUSY`.

### 4. An expired claim is free

The call's own way deletes an expired claim before it compares arguments. The look does the same, so an expired key with other arguments queues as a first send instead of running ahead.

## Risks / Trade-offs

- [A store that answers no claim read for the whole intake wait refuses first sends behind a queue] → The refusal is retryable, and the next send reads again. A store that slow accepts few saves in any case.
- [A resend of a save with an unknown outcome waits for the queue] → It gets its receipt at once, and the receipt says that the outcome is not confirmed.
