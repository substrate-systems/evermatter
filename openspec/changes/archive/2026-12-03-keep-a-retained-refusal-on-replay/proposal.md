## Why

A replay that stopped before its commit is replayed under a fresh identity, so a dead attempt never leaves a save stuck. When the stop came after the save was refused definitively but before the queue recorded that refusal, the fresh identity discarded the refusal and the save could later land, although its caller had been told it was refused.

## What Changes

- A retained refusal records the replay generation it belongs to, beside an additive index on the refusal scope, receipt and generation.
- Before the drainer gives an unrecorded replay a fresh identity, it looks up a retained refusal for that identity with a read-only, indexed, bounded query. When one exists, the replay keeps its identity and reports the refusal unchanged. When the lookup cannot answer in time, the drainer waits and looks again.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: a new requirement keeps a retained refusal's replay identity, as the one exception to the fresh identity of the at-most-once replay requirement.

## Impact

- `src/exomem/write_intake.py` and `src/exomem/writer_lease.py`: one additive column and index in the idempotency store; no stored data is rewritten.
