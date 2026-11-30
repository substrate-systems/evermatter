## Why

A write can time out after the store takes it and return no reference. The caller cannot tell whether the write is still running, committed, or failed. An identical resend that meets the first attempt still executing gets `MUTATION_ACKNOWLEDGEMENT_PENDING` with no reference to check.

Saves accepted as queued can also fail later in the background, and nobody learns of it. The current notice names a failure once, on one reply of the login that sent it. When that reply never arrives the notice is lost, and the owner's other logins never hear of it. The owner lists show the oldest saves first and stop at their limit, so newer failures disappear behind older ones.

## What Changes

- Record a save in the existing intake before the store can take it. Return one reference that the caller can check until it has a terminal outcome.
- Report accepted, committed, and failed states with the same reference. Keep uncertainty visible when recovery cannot establish whether a write committed.
- Answer a covered save that meets `MUTATION_ACKNOWLEDGEMENT_PENDING` with a receipt that settles through the earlier claim, so the caller has a reference to check.
- Retry the files of an accepted Source batch that a busy boundary refused, from their kept originals and on the same receipt, which keeps each file's outcome until it settles. Until task 5.9, the managed default stays `recover`, which runs a fetched batch inline with the old behaviour, so this fix is opt-in meanwhile.
- Show a caller its accepted writes alongside recall, direct reads, and search. Keep their proposed contents out of canonical results.
- Keep the same reference on a resend and recheck the caller's authority before applying the save or releasing its receipt.
- Before acceptance, check only what the request decides. Leave refusals that read vault state to the replay.
- Replace the once-only failure notice with an `unsettled_writes` block on every recall reply, and every reply to a save the intake admits. It names the caller's own unsettled saves until each is applied or dismissed, and gives other owner logins a content-free count.
- List failed saves newest first, with a continuation, in the owner's queued-write review and the local `evermatter intake list`.
- End the save at the head of the queue as failed after a set wait, 30 minutes by default, so one outage no longer holds the whole queue. Count a failed save's kept originals against the byte cap until it is dismissed.

## Capabilities

### Modified Capabilities

- `busy-write-intake` owns durable acceptance, terminal settlement, the receipt lookup, the owner lists, and the `unsettled_writes` block.
- `recall-read-path` discloses a caller's accepted writes until the ordinary committed-write overlay takes over.

## Impact

The change reuses the intake database, drainer, dispatcher, and receipt lookup. It changes responses for covered knowledge writes, adds a bounded status field to reads, and adds the `unsettled_writes` block to recall and write replies. It retires the `queued_writes_failed` reply field. Disposal of existing failures, live rollout, and model defaults are outside this change.
