## Why

A write can time out after the store takes it and return no reference. The caller cannot tell whether the write is still running, committed, or failed. An identical resend that meets the first attempt still executing gets `MUTATION_ACKNOWLEDGEMENT_PENDING` with no reference to check.

Saves accepted as queued can also fail later in the background, and nobody learns of it. The current notice names a failure once, on one reply of the login that sent it. When that reply never arrives the notice is lost, and the owner's other logins never hear of it. The owner lists show the oldest saves first and stop at their limit, so newer failures disappear behind older ones.

## What Changes

- Record a save in the existing intake before the store can take it. Return one reference that the caller can check until it has a terminal outcome.
- Report accepted, committed, and failed states with the same reference. Keep uncertainty visible when recovery cannot establish whether a write committed.
- Answer a covered save that meets `MUTATION_ACKNOWLEDGEMENT_PENDING` with a receipt that settles through the earlier claim, so the caller has a reference to check.
- Retry the files of an accepted Source batch that a busy boundary refused, from their kept originals and on the same receipt, which keeps each file's outcome until it settles. This retry is unavailable until task 5.9 is done, after tasks 1.1, 1.2, 2.1 to 2.4 and 4.1. `EXOMEM_EARLY_WRITE_RECEIPTS` does not turn on this retry alone: it turns on pre-dispatch acceptance for every covered save. On the default `recover` path, the 2026-11-29 behaviour is unchanged.
- Settle a save whose reply names rows or files that it did not apply as failed with `SAVE_INCOMPLETE`, keeping its content. Examples are a queued `on_reject: "skip"` batch with rejected rows and an accepted Source batch with a file that could not be fetched. The receipt stays in `unsettled_writes` until the owner dismisses it, because a rejected row is a failure the caller must learn of. A partly stored batch that ends any other way also settles `SAVE_INCOMPLETE`, with the ending refusal's code in `cause`. The inline replies carry the same `unapplied` key.
- Retry a Records save that another write or a native edit overtook with `COLLECTION_STORE_BASIS_MOVED`, unless a guard that its caller pinned moved: that save keeps its `STALE_RECORD` refusal. A change to the collection's summary, log or history pages no longer refuses a Records save.
- Lead the receipt read of a save whose link value names no page yet with the field it names, from the outcome's `links_without_page` list.
- These settlement rules apply to every queued save, not only to Source batches.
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
- `records` names the rows that an inline `bulk_upsert` reply did not apply, in its `unapplied` key.
- `attachment-source-ingestion` names the files that a Source batch reply did not store, in its `unapplied` key.
- `client-artifact-preservation` names the files that an Evidence batch reply did not store, in its `unapplied` key.

## Impact

The change reuses the intake database, drainer, dispatcher, and receipt lookup. It changes responses for covered knowledge writes, adds a bounded status field to reads, and adds the `unsettled_writes` block to recall and write replies. It retires the `queued_writes_failed` reply field. Disposal of existing failures, live rollout, and model defaults are outside this change.
