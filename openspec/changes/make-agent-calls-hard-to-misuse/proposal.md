# Make agent calls hard to misuse

## Why

Agents calling the public tools get stuck in retry loops that a better reply would prevent. Observed against v0.213.0:

- `edit_record` and `add_record` revealed one missing field per call, so an agent needed four calls to learn four required fields.
- `save_evidence` given `file`, and `query_records` given a text `query`, were refused with no pointer to the field or tool that takes the value.
- `edit_record` given the record key that a query returns queued the write, then failed at commit with `ITEM_ID_IS_KEY`. Only the row `id`, which changes on every edit, works. No write reply returns that id, so an agent cannot edit a row it just added without querying first.

## What Changes

The decision: **a refusal names every problem in one reply and points to where a misplaced value belongs, a record id the write cannot use is refused before anything queues, and every Records and Planning write reply returns the id the next edit takes.**

- A typed tool's argument refusal names every missing field, every unknown field and the first other error of each field, in the tool's own field names. The error code stays `MISSING_ARGUMENT` when fields are only missing and `INVALID_ARGUMENT` otherwise.
- An unknown field that another typed tool takes, or that this tool takes under another name for a value of that type, is named with where it belongs. A moved field rides in `retry_with` with the caller's own value. `retry` stays the call that can succeed and is absent when a required value is missing.
- `edit_record` and `edit_plan_item` refuse a `record` or `item` value shaped like a record key, or shaped like no id at all, before the write queues. The check reads no page, so an edit of a row that an earlier queued save will create still queues.
- `add_record`, `edit_record`, `add_plan_item` and `edit_plan_item` replies carry the row's `id` at its committed version. The stale-edit check on that id is unchanged.

## Capabilities

### Modified Capabilities

- `command-surface`: argument refusals on typed tools name every problem and point a misplaced field to where it belongs.
- `semantic-write-contract`: row writes refuse an unusable id before queueing and return the id the next edit takes.

## Impact

`src/exomem/public_surface.py` (refusal formatting), `src/exomem/public_tools.py` (record and plan item id shape), the Records and Planning write receipts, and their tests. The published tool schemas do not change. The Records and Planning reply gains one field, `id`, so the tool-surface digest moves and the ChatGPT connector draft needs its manual refresh after release.
