# Make agent calls hard to misuse

## Why

Agents calling the public tools get stuck in retry loops that a better reply would prevent. Observed against v0.213.0:

- `edit_record` and `add_record` revealed one missing field per call, so an agent needed four calls to learn four required fields.
- `save_evidence` given `file`, and `query_records` given a text `query`, were refused with no pointer to the field or tool that takes the value.
- `edit_record` given the record key that a query returns queued the write, then failed at commit with `ITEM_ID_IS_KEY`. The key names no version of the row, so only the row `id` works.
- No Records or Planning write reply returned the row `id` that the next edit takes, so an agent could not edit a row it just added without querying first.

## What Changes

The decision: **a refusal names every problem in one reply and points to where a misplaced value belongs, a record key is refused before anything queues, and every Records and Planning write reply returns the id the next edit takes.**

- A typed tool's argument refusal names every missing field, every unknown field and the first other error of each field, in the tool's own field names. The error code stays `MISSING_ARGUMENT` when fields are only missing and `INVALID_ARGUMENT` otherwise.
- An unknown field that another typed tool takes, or that this tool takes under another name for a value of that type, is named with where it belongs. A moved field rides in `retry` with the caller's own value only where its type alone decides: it fits exactly one free field of the tool. `retry` is the call that can succeed: it is absent unless the move supplies every missing required value.
- `edit_record` and `edit_plan_item` refuse a `record` or `plan_item` value that is a bare record key before the write queues. The check reads no page and no other string: a row id that no row carries yet, and any form that the commit binds, still queue. The stale-edit check stays.
- `add_record`, `edit_record`, `add_plan_item` and `edit_plan_item` replies carry the row's `id` at its committed version. The stale-edit check on that id is unchanged.

## Capabilities

### Modified Capabilities

- `command-surface`: argument refusals on typed tools name every problem and point a misplaced field to where it belongs.
- `semantic-write-contract`: row writes refuse a record key before queueing and return the id the next edit takes.

## Impact

`src/exomem/public_surface.py` and `src/exomem/wire_refusal.py` (refusal formatting), the Records and Planning write receipts, and their tests. `src/exomem/public_tools.py` and `src/exomem/collection_refs.py` (the key refusal). Record identity binding at commit belongs to the keep-every-write-attempt change; this change adds only the key refusal. The published tool schemas and the tool-surface digest do not change: typed tools publish no output schema, so the added reply field `id` needs no connector refresh.
