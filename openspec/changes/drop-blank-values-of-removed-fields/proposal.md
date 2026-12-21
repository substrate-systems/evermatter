## Why

A collection cannot lose a field that its items hold only as blanks. A revise validates every current item against the proposed schema, and an item that holds the removed field as `null` or `""` fails that check as an unknown field. The revise refuses with `SCHEMA_UNKNOWN_FIELD` and no remedy. A caller can clear the field item by item, with a Records `bulk_upsert` that replaces the items or a Planning update that sets the field to `null`, but nothing tells it so, and for thousands of blank items that is the wrong job to hand an agent.

## What Changes

- A blank is `null` or an empty string: the values that the store's `exists` predicate already treats as absent. An empty list or object is a value.
- A store-mode revise that removes an optional field first clears that field's blanks through the collection's ordinary writes: Records `bulk_upsert` batches that replace the items without the field, and Planning updates that set it to `null`. Each batch commits on its own and holds the writer no longer than an ordinary bulk write, so a collection of any size clears without a long stall. This covers Records and Planning revises and a manifest edit applied through edit-back.
- The revise then runs as today. Any blank that a concurrent write added meanwhile is cleared inside the revise's own mutation.
- Clearing a blank optional value changes nothing a reader sees, so a revise that fails afterwards leaves the collection correct; the cleared items keep their history.
- Validate reports how many items would be cleared. The revise result reports how many were cleared beside its receipt, which stays unchanged; a replay reports none, because it clears nothing.
- A revise that removes a field still refuses with `SCHEMA_UNKNOWN_FIELD` before any write when an item holds a value in it, or when the field is required and an item holds a blank. The refusal names the field, how many items hold it, up to ten of their item keys, the `exists` query that lists them, and the call that clears them: a Records `bulk_upsert` of the items without the field, or a Planning update with the field set to `null`. For a required field it says to make the field optional with a revise first.
- File-mode collections keep the current refusal. File mode is being retired.

## Capabilities

### Modified Capabilities

- `structured-collections`: a store-mode revise clears blanks of a removed optional field through ordinary batched writes, and its refusal names the items and the calls that clear them.

## Impact

`collection_store/writer.py` (`_prepare_revision`, `revise_collection`, the edit-back revise route), `collection_store/removed_fields.py`, and the revise result in the Records and Planning tool layers, with tests in the writer, typed-storage, summary, Planning and edit-back store suites. No schema, receipt or event format changes.
