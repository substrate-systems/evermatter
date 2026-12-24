## Context

A keyed save has a claim: one row of the idempotency store with the digest of its arguments, its state and its result. The call's own way looks at the claim, answers a finished save from it, refuses a key with other arguments, and runs the call again when the claim's outcome is not known and no row holds it.

The queue replays a row under the row's own identity. A row can also carry the key and the digest of the caller's claim. The drainer then replays the call through that claim. Until now only the receipt of a call whose claim was open carried them. It settles from the claim, and it runs the call only when the call's own request ended here before its commit.

## Goals / Non-Goals

**Goals:**

- One save per key, whichever way answers the resend.
- No save that the queue covers passes a save that was queued before it.
- No answer to a call denies a save that landed.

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
- Its outcome is unknown and nothing runs it: the call is queued as in decision 1 and runs in its turn, unless a row holds the claim. If the save adds content, its reply names the possible second copy.

Without a queue nothing can be passed, and a call with either claim takes its own way as before. If the store then stays busy, a call with an unknown claim is queued as in decision 1. The ways that cannot queue it then, an early receipt and those of decision 3, answer a refusal with `committed: null`. The call's own way ends an unknown claim before it waits for the store. If that run writes nothing, the claim stands again as it was, because a free key would deny a save that may have landed. If the caller has left with an open receipt, the claim ends as before, because the receipt runs the call under that key. A queue can also form while the call waits; the call then follows the rule for a queue.

The claim is read only after the store proved busy or a queue exists, so a save on a free store pays for no extra read. A resend that meets a busy store without a queue therefore answers after the intake wait, not after the longer wait of its own way.

### 3. A busy answer asks the claim

The ways that end in a busy refusal without queueing are the answer budget, an append to a file in the managed inventory, and an intake that is switched off. Each of them asks for the claim before it repeats the refusal, and an answer budget also ends these reads. By then its wait is spent, so the claim is still read again for a short moment: one missed read would lose the input of a first send. A free key keeps `committed: false`, and the input is kept as before. A complete saved result answers that an identical save already landed. Other arguments answer `IDEMPOTENCY_KEY_REUSED`.

A claim that proves a commit answers the committed-uncertain error, and tells the caller to keep the key. The mutation terminal contract keeps that error for a terminal record that could not be stored. A stored result that is not complete is one more case, because the caller has to do the same. An unread claim answers a retryable refusal with an unknown outcome, which says that this send saved nothing. Neither keeps the input, because its redeem could write the save twice.

### 4. A full queue keeps no input of a call whose claim is unread or unknown

The queue can refuse a call: it is full, or it holds the most saves of a login that is not verified yet. If the call's claim is unread or unknown, the refusal says `committed: null`, that this send saved nothing, that no copy of it is kept, and that the same call can be sent again. Within the retry window, the same call sent again is judged by its claim.

Alternatives:

- Say `committed: false` and keep the input. A redeem runs under a key of its own, so it writes a landed save twice.
- Keep the input and redeem it through the call's own claim. The claim does not live long enough. The claim of a landed save that carried no key of its own expires after ten minutes, and a kept input is named to the owner only after ten minutes. The redeem would then find a free key and write the save twice. A redeem with a correction also has other arguments than the claim, which would refuse it. To keep the input safely, the service must first read the claim while it exists, which is a change of its own.

### 5. An expired claim is free

The call's own way deletes an expired claim before it compares arguments. The look does the same, so an expired key with other arguments queues as a first send instead of running ahead.

## Risks / Trade-offs

- [The retry window of a landed save ends while the row waits, and another save removes the expired claim] → The save is stored twice. This needs an unread claim of a landed save and a queue that waits longer than the rest of the window.
- [Other arguments under a key whose claim was unread are refused only in their turn] → The receipt names the refusal and keeps the input.
- [The queue's file cannot be written] → A save with a free claim still runs at once, as before. One with an unread claim is refused, because it could pass the saves that wait. When the state of the queue cannot be read, it counts as empty, as before.
- [A refusal with an unknown outcome keeps no input] → The refusal says that this send saved nothing and asks for the same call again. A client that does not send it again loses the save if no earlier send landed. One that sends it again after the retry window of a landed save stores it twice.
- [The queue gives up a save whose claim it never asked] → Its receipt and each answer about it say `committed: null`. By default the queue gives up after thirty minutes, and the claim of a save without a key of its own ends after ten. The same call sent again is then queued again, and if another save has removed the expired claim, the text is stored twice. The failure therefore says to read the target first. The later notice of failed saves still says that the save was not saved, and asks for it again.
- [A refusal without a write lands just as the caller leaves with a receipt] → The unknown claim can stand again before the call is marked as receipted. The receipt then ends as not confirmed, and the call is not run again by itself.
- [A send that is refused for good lies between an unknown save that had landed and its resend] → The text stands twice, and the reply does not name the second copy. This was so before.
- [A queued resend of an unknown save is refused for good in its turn] → The key is free then, and the receipt says `committed: false`. Only the call's own way keeps the unknown claim. A later change can give the queue the same rule.
