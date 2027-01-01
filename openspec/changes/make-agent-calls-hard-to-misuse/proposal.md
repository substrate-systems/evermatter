# Make agent calls hard to misuse

## Why

Agents calling the public tools get stuck in retry loops that a better reply would prevent. Observed against v0.213.0:

- `edit_record` and `add_record` revealed one missing field per call, so an agent needed four calls to learn four required fields.
- `save_evidence` given `file`, and `query_records` given a text `query`, were refused with no pointer to the field or tool that takes the value. (`upload_files` given `files` was fixed separately after v0.213.0 and is not part of this change.)
- `edit_record` given the record key that a query returns queued the write, then failed at commit with `ITEM_ID_IS_KEY`. The key names no version of the row, so only the row `id` works.
- No Records or Planning write reply returned the row `id` that the next edit takes, so an agent could not edit a row it just added without querying first.

## What Changes

The decision: **a refusal names every problem in one reply and points to where a misplaced value belongs, a record key that cannot name the edit is refused before anything queues, and every Records and Planning write reply returns the id the next edit takes.**

- A typed tool's argument refusal names every missing field, every unknown field and the first other error of each field, in the tool's own field names. The error code stays `MISSING_ARGUMENT` when fields are only missing and `INVALID_ARGUMENT` otherwise.
- An unknown field gets no `retry`, because a close spelling can be the opposite field (`no_overwrite` and `overwrite`, `ascending` and `descending`). The refusal names this tool's close spellings first, then the other typed tools that declare the exact name, three at most and then a count. With neither, `candidates` lists the missing required fields, then the other fields in declared order. A value's type never picks a field.
- `edit_record` and `edit_plan_item` refuse a `record` or `plan_item` value shaped like a record key or another memory id (any UUID-form value) before the write is queued, and say so. The exception is an edit of fields that have not changed since the row was added, which the key alone may name (`take-an-edit-that-names-its-row-by-key`). Where the caller may read the row, the refusal gives the row's current id and what the row has in the sent fields; a long value is cut, and the text is named but not shown. The check refuses no other string: a well-formed row id, and any form that the commit binds, go on to the store, which decides whether the row exists. The stale-edit check stays.
- `add_record`, `edit_record`, `add_plan_item` and `edit_plan_item` replies carry the row's `id` at its committed version. The stale-edit check on that id is unchanged.

## Capabilities

### Modified Capabilities

- `command-surface`: argument refusals on typed tools name every problem and point a misplaced field to where it belongs.
- `semantic-write-contract`: row writes refuse a record key before queueing and return the id the next edit takes.

## Impact

`src/evermatter/public_surface.py` and `src/evermatter/wire_refusal.py` (refusal formatting), the Records and Planning write receipts, and their tests. `src/evermatter/public_tools.py`, `src/evermatter/collection_refs.py` and `src/evermatter/row_refusal.py` (the key refusal, and the row's id and values on it). Record identity binding at commit belongs to the keep-every-write-attempt change; this change adds only the key refusal. The published tool schemas and the tool-surface digest do not change: typed tools publish no output schema, so the added reply field `id` needs no connector refresh.

This change also carries the plain-settings follow-ups that shipped on the same branch:

- `memory_settings` replies to coding agents carry the hook cadence, and keep every other context.
- An empty `memory_settings` reset counts as no reset, so the call shows the settings.
- The context choices (prominence levels) have one source, and the route flag is required.
- `read_instructions` answers every tool it lists.
- `docs/prominence.md` names `memory_settings` as the MCP route to change the level.
