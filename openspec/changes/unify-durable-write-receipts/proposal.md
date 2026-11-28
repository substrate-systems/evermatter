## Why

A write can time out after the store takes it and return no reference. The caller cannot tell whether the write is still running, committed, or failed.

## What Changes

- Record a save in the existing intake before the store can take it. Return one reference that the caller can check until it has a terminal outcome.
- Report accepted, committed, and failed states with the same reference. Keep uncertainty visible when recovery cannot establish whether a write committed.
- Show a caller its accepted writes alongside recall, direct reads, and search. Keep their proposed contents out of canonical results.
- Keep the same reference on a resend and recheck the caller's authority before applying the save or releasing its receipt.

## Capabilities

### Modified Capabilities

- `busy-write-intake` owns durable acceptance, terminal settlement, and the existing receipt lookup.
- `recall-read-path` discloses a caller's accepted writes until the ordinary committed-write overlay takes over.

## Impact

The change reuses the intake database, drainer, dispatcher, and receipt lookup. It changes responses for covered knowledge writes and adds a bounded status field to reads. Disposal of existing failures, live rollout, and model defaults are outside this change.
